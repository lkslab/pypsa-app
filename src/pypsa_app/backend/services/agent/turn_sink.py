"""The in-process half of a turn, with its sink, signals and terminal writes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, assert_never

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentRun,
    AgentSession,
    MessageStatus,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    ChangedFileEntry,
    ChartPart,
    CompactionPart,
    MessageFailure,
    MessagePart,
    ReportRefPart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.session_events import (
    PartFrame,
    ProjectFrame,
    Resource,
    TextDeltaFrame,
    ToolResultFrame,
    WireFrame,
)
from pypsa_app.backend.services.agent.monitors import monitors_frame
from pypsa_app.backend.services.agent.session_log import SessionLog, publish
from pypsa_app.backend.services.agent.session_view import message_frame, session_frame
from pypsa_app.backend.services.agent.skills import record_loads
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.titles import apply_title
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.study.review import store_review
from pypsa_app.backend.workdir.git import (
    anchor_ref,
    commit_tree_of,
    diff_summary,
    snapshot_tree,
)
from pypsa_app.backend.workdir.paths import has_workflow

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.turn import Outcome

logger = logging.getLogger(__name__)

FINALS: dict[Outcome, MessageStatus] = {
    "complete": MessageStatus.COMPLETE,
    "error": MessageStatus.ERROR,
    "cancelled": MessageStatus.CANCELLED,
    "interrupted": MessageStatus.INTERRUPTED,
}


@dataclass(frozen=True)
class TextDelta:
    """A piece of the reply's text, extending the tail text part."""

    delta: str


@dataclass(frozen=True)
class ToolResult:
    """A tool's outcome, patching its call part's summary."""

    id: str
    summary: str
    touched: list[Resource]


@dataclass(frozen=True)
class Usage:
    """The turn's token counts so far, written to the row."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


@dataclass(frozen=True)
class Failed:
    """Why the turn failed, written to the row at settle. The last one wins."""

    failure: MessageFailure


@dataclass(frozen=True)
class MonitorsChanged:
    """A monitor armed by the turn: the list is published after the next commit."""


@dataclass(frozen=True)
class History:
    """The turn's new model messages, written to the row."""

    messages: list[dict[str, Any]]


@dataclass(frozen=True)
class StudyReviewWrite:
    """A complete bundle review to store on its study with the delegation's row."""

    study_id: uuid.UUID
    bundle_hash: str
    review: dict[str, Any]


@dataclass(frozen=True)
class DelegationEnd:
    """A finished delegation, written as an ``AgentRun`` row."""

    call_id: str
    agent: str
    parent_call_id: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    status: Literal["succeeded", "failed"]
    error: str | None
    requests: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    started_at: datetime
    study_review: StudyReviewWrite | None = None


@dataclass(frozen=True)
class TitleProposed:
    """Names the turn proposes, applied through the guards at commit."""

    session_title: str | None
    project_name: str | None


@dataclass(frozen=True)
class Compacted:
    """The history summary, written to the row beside a compaction part."""

    summary: str


@dataclass(frozen=True)
class NewPart:
    """A part to set: replaces its identity twin, else appends."""

    part: MessagePart


type TurnSignal = (
    TextDelta
    | ToolResult
    | Usage
    | Failed
    | MonitorsChanged
    | History
    | DelegationEnd
    | TitleProposed
    | Compacted
    | NewPart
)

type _LiveFrame = TextDeltaFrame | PartFrame | ToolResultFrame


def place(parts: Sequence[MessagePart], part: MessagePart) -> int:
    """The index ``part`` takes, its identity twin's or else the end."""
    for i, existing in enumerate(parts):
        if (
            isinstance(part, ChartPart)
            and isinstance(existing, ChartPart)
            and existing.directive == part.directive
        ) or (
            isinstance(part, ReportRefPart)
            and isinstance(existing, ReportRefPart)
            and existing.report_id == part.report_id
        ):
            return i
    return len(parts)


def snapshot_turn(
    db: Session, session_id: uuid.UUID, message_id: uuid.UUID
) -> ChangeCardPart | None:
    """Snapshot the workflow tree without committing, returning a change card."""
    session = db.get(AgentSession, session_id)
    project = session.project if session is not None else None
    if project is None or not has_workflow(project):
        return None

    to_tree = snapshot_tree(project)
    anchor_ref(project, f"turns/{message_id}", to_tree)
    message = db.get(AgentMessage, message_id)
    if message is not None:
        message.tree_sha = to_tree

    # Base is the latest snapshot from before this turn's prompt (superseded
    # attempts included: their edits are real disk state), so a regenerated
    # reply diffs from the base the replaced one used. Else the pin's tree.
    base_filter = [
        AgentMessage.session_id == session_id,
        AgentMessage.id != message_id,
        AgentMessage.tree_sha.isnot(None),
    ]
    prompt = (
        db.get(AgentMessage, message.prompt_id)
        if message is not None and message.prompt_id is not None
        else None
    )
    if prompt is not None:
        base_filter.append(AgentMessage.created_at < prompt.created_at)
    base = (
        db.query(AgentMessage)
        .filter(*base_filter)
        .order_by(AgentMessage.created_at.desc())
        .first()
    )
    from_tree = base.tree_sha if base is not None else None
    if from_tree is None and project.workflow_sha:
        from_tree = commit_tree_of(project, project.workflow_sha)

    if from_tree is None or from_tree == to_tree:
        return None
    files = diff_summary(project, from_tree, to_tree)

    return ChangeCardPart(
        type="change-card",
        files=[
            ChangedFileEntry(
                path=f.path,
                status=f.status,
                additions=f.additions,
                deletions=f.deletions,
            )
            for f in files
        ],
        from_tree=from_tree,
        to_tree=to_tree,
    )


def _run_from(
    signal: DelegationEnd, session_id: uuid.UUID, message_id: uuid.UUID
) -> AgentRun:
    return AgentRun(
        session_id=session_id,
        message_id=message_id,
        call_id=signal.call_id,
        agent=signal.agent,
        parent_call_id=signal.parent_call_id,
        input=signal.input,
        output=signal.output,
        status=signal.status,
        error=signal.error,
        requests=signal.requests,
        input_tokens=signal.input_tokens,
        output_tokens=signal.output_tokens,
        cache_read_tokens=signal.cache_read_tokens,
        cache_write_tokens=signal.cache_write_tokens,
        started_at=signal.started_at,
        finished_at=utcnow(),
    )


def _dump(parts: Sequence[MessagePart]) -> dict[str, Any]:
    return AgentMessageParts(parts=list(parts)).model_dump(mode="json")


def _request_turn_publish(db: Session, row: AgentMessage) -> None:
    """Ask for the turn's workdir changes to be snapshotted, never failing the turn."""
    session = db.get(AgentSession, row.session_id)
    if session is None:
        return
    try:
        with db.begin_nested():
            request_publish(db, session.project_id, cause="turn", message_id=row.id)
    except Exception:
        logger.warning(
            "Failed to request a publish for the agent turn",
            extra={"message_id": str(row.id)},
            exc_info=True,
        )


def finalize_row(
    db: Session,
    row: AgentMessage,
    status: MessageStatus,
    parts: list[MessagePart],
    failure: MessageFailure | None,
) -> bool:
    """Settle the locked row with ``parts`` plus the snapshot's change card.

    True when this call won the row.
    """
    card: ChangeCardPart | None = None
    try:
        card = snapshot_turn(db, row.session_id, row.id)
    except Exception:
        logger.warning(
            "Failed to snapshot agent turn",
            extra={"message_id": str(row.id)},
            exc_info=True,
        )
    if card is not None:
        parts = [*parts, card]
    _request_turn_publish(db, row)
    # Sessions here do not autoflush, and the guarded UPDATE must land last.
    db.flush()
    return settle_message(
        db,
        row.id,
        status,
        parts=_dump(parts),
        parts_seq=row.parts_seq,
        failure=failure.model_dump(mode="json") if failure is not None else None,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        model_messages=row.model_messages,
        compact_summary=row.compact_summary,
    )


def _lock_row(db: Session, message_id: uuid.UUID) -> AgentMessage | None:
    return db.scalars(
        select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
    ).one_or_none()


@dataclass(frozen=True)
class _Entry:
    """One put: the signal as given and the live frame it publishes, if any."""

    signal: TurnSignal
    wire: _LiveFrame | None


@dataclass
class _Landed:
    """What a flush's locked transaction changed beyond the row."""

    session: bool = False
    project_name: str | None = None
    monitors: bool = False


class TurnSink:
    """The one fold over a turn's message, publishing frames and keeping the parts."""

    def __init__(
        self,
        log: SessionLog,
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        *,
        parts: Sequence[MessagePart],
        window: float = 0.075,
    ) -> None:
        self._log = log
        self._session_id = session_id
        self._message_id = message_id
        self._window = window
        self._parts: list[MessagePart] = list(parts)
        self._entries: list[_Entry] = []
        self._flushed = 0
        # Set before a flush awaits, so text merges only into entries no flush took.
        self._taken = 0
        self._failure: MessageFailure | None = None
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.gone = asyncio.Event()

    def put(self, signal: TurnSignal) -> None:
        """Fold ``signal`` into the parts and queue it for the next flush."""
        wire: _LiveFrame | None
        match signal:
            case TextDelta():
                self._put_delta(signal)
                return
            case NewPart(part=part):
                index = place(self._parts, part)
                self._set(index, part)
                wire = PartFrame(message_id=self._message_id, index=index, part=part)
            case Compacted():
                marker = CompactionPart(type="compaction")
                self._set(len(self._parts), marker)
                wire = PartFrame(
                    message_id=self._message_id,
                    index=len(self._parts) - 1,
                    part=marker,
                )
            case ToolResult():
                self._fill_summary(signal)
                wire = ToolResultFrame(
                    message_id=self._message_id,
                    id=signal.id,
                    summary=signal.summary,
                    touched=signal.touched,
                )
            case Failed():
                self._failure = signal.failure
                wire = None
            case Usage() | History() | DelegationEnd() | TitleProposed():
                wire = None
            case MonitorsChanged():
                wire = None
            case _:
                assert_never(signal)
        self._queue(signal, wire)

    def _queue(self, signal: TurnSignal, wire: _LiveFrame | None) -> None:
        self._entries.append(_Entry(signal, wire))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._pump())

    def _set(self, index: int, part: MessagePart) -> None:
        if index == len(self._parts):
            self._parts.append(part)
        else:
            self._parts[index] = part

    def _put_delta(self, signal: TextDelta) -> None:
        last = self._entries[-1] if self._entries else None
        if (
            last is not None
            and isinstance(last.signal, TextDelta)
            and len(self._entries) > self._taken
        ):
            merged = TextDelta(last.signal.delta + signal.delta)
            self._entries[-1] = _Entry(
                merged, TextDeltaFrame(message_id=self._message_id, delta=merged.delta)
            )
        else:
            self._queue(
                signal, TextDeltaFrame(message_id=self._message_id, delta=signal.delta)
            )
        tail = self._parts[-1] if self._parts else None
        if isinstance(tail, TextPart):
            self._parts[-1] = TextPart(type="text", text=tail.text + signal.delta)
        else:
            self._parts.append(TextPart(type="text", text=signal.delta))

    def _fill_summary(self, signal: ToolResult) -> None:
        for i, existing in enumerate(self._parts):
            if isinstance(existing, ToolCallPart) and existing.id == signal.id:
                self._parts[i] = existing.model_copy(update={"summary": signal.summary})

    async def _pump(self) -> None:
        while self._flushed < len(self._entries) and not self.gone.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), self._window)
            if self._stop.is_set():
                return
            try:
                async with self._lock:
                    if not await self._flush(None):
                        return
            except Exception:
                logger.warning(
                    "Failed to flush agent turn events",
                    extra={"message_id": str(self._message_id)},
                    exc_info=True,
                )
                return

    async def _halt(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def finish(self, outcome: Outcome) -> bool:
        """Flush the rest, snapshot, settle the row and its job in one commit.

        True once the row settled. False when it was gone or already settled.
        """
        await self._halt()
        async with self._lock:
            return await self._flush(outcome)

    async def aclose(self) -> None:
        """Stop the flush task without a terminal write."""
        await self._halt()

    async def _flush(self, outcome: Outcome | None) -> bool:
        if self.gone.is_set():
            return False
        taken = len(self._entries)
        batch = self._entries[self._flushed : taken]
        # A copy, so a put racing the commit never tears this flush.
        parts = list(self._parts)
        self._taken = taken
        live = [e.wire for e in batch if e.wire is not None]
        ids = await publish(self._log, self._session_id, live)
        last_id = ids[-1] if ids else None

        after = await asyncio.to_thread(self._commit, parts, batch, outcome, last_id)
        if after is None:
            self.gone.set()
            return False
        self._flushed = taken
        await publish(self._log, self._session_id, after)
        return True

    def _commit(
        self,
        parts: list[MessagePart],
        batch: list[_Entry],
        outcome: Outcome | None,
        last_id: str | None,
    ) -> list[WireFrame] | None:
        """The locked transaction of one flush, then the frames it made true.

        None when the row is gone or settled elsewhere.
        """
        with new_session() as db:
            row = _lock_row(db, self._message_id)
            if row is None or row.status not in OPEN_STATUSES:
                # Gone or settled elsewhere: the turn is over, its job still closes.
                db.rollback()
                jobs.mark_done(db, "turn", self._message_id)
                db.commit()
                return None
            landed = _Landed()
            for entry in batch:
                self._apply(db, row, entry.signal, landed)

            if last_id is not None:
                row.parts_seq = last_id
            if batch:
                row.parts = _dump(parts)
            if outcome is not None:
                status = FINALS[outcome]
                if not finalize_row(db, row, status, parts, self._failure):
                    db.rollback()
                    jobs.mark_done(db, "turn", self._message_id)
                    db.commit()
                    return None
                if status is MessageStatus.COMPLETE and record_loads(
                    db, row.session_id, _dump(parts)["parts"], row.created_at
                ):
                    landed.session = True
                jobs.mark_done(db, "turn", row.id)
            db.commit()

            frames: list[WireFrame] = []
            session = row.session
            if landed.session:
                db.refresh(session)
                frames.append(session_frame(session))
            if landed.project_name is not None:
                frames.append(
                    ProjectFrame(
                        project_id=session.project_id, name=landed.project_name
                    )
                )
            if landed.monitors:
                frames.append(monitors_frame(db, self._session_id))
            if outcome is not None:
                db.refresh(row)
                frames.append(message_frame(row))
            return frames

    @staticmethod
    def _apply(
        db: Session, row: AgentMessage, signal: TurnSignal, landed: _Landed
    ) -> None:
        """Write one signal to the locked row, noting what else it changed."""
        match signal:
            case History():
                row.model_messages = signal.messages
            case Compacted():
                row.compact_summary = signal.summary
            case Usage():
                row.input_tokens = signal.input_tokens
                row.output_tokens = signal.output_tokens
                row.cache_read_tokens = signal.cache_read_tokens
                row.cache_write_tokens = signal.cache_write_tokens
            case DelegationEnd():
                db.add(_run_from(signal, row.session_id, row.id))
                if signal.study_review is not None:
                    store_review(
                        db,
                        signal.study_review.study_id,
                        signal.study_review.review,
                        signal.study_review.bundle_hash,
                    )
            case TitleProposed():
                title, project_name = apply_title(db, row.session_id, signal)
                landed.session = landed.session or title is not None
                landed.project_name = project_name
            case MonitorsChanged():
                landed.monitors = True
            case TextDelta() | ToolResult() | Failed() | NewPart():
                pass
            case _:
                assert_never(signal)


def interrupt_turn(db: Session, message_id: uuid.UUID) -> bool:
    """Settle an open turn INTERRUPTED with its parts kept, and close its job.

    True when this call won the row. Never commits.
    """
    won = settle_message(db, message_id, MessageStatus.INTERRUPTED)
    jobs.mark_done(db, "turn", message_id)
    return won
