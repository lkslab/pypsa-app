"""The in-process half of a turn, with its sink, signals and terminal writes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, assert_never

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import has_workflow
from pypsa_app.backend.models import (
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
    ChartRefPart,
    CompactionPart,
    MessagePart,
    QuestionPart,
    ReportRefPart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.turn_events import (
    BoardEvent,
    DoneEvent,
    FailureEvent,
    Outcome,
    PartEvent,
    SnapshotEvent,
    TextDeltaEvent,
    TitleEvent,
    ToolResultEvent,
    UsageEvent,
    WireEvent,
)
from pypsa_app.backend.services.agent.session import apply_generated_title
from pypsa_app.backend.services.agent.skills import record_loads
from pypsa_app.backend.services.agent.status import OPEN_STATUSES, settle_message
from pypsa_app.backend.services.agent.turn_log import LogEntry, TurnLog
from pypsa_app.backend.services.projects.git import (
    anchor_ref,
    commit_tree_of,
    diff_summary,
    snapshot_tree,
)
from pypsa_app.backend.services.projects.project import apply_generated_project_name

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

FINALS: dict[Outcome, MessageStatus] = {
    "complete": MessageStatus.COMPLETE,
    "error": MessageStatus.ERROR,
    "cancelled": MessageStatus.CANCELLED,
    "interrupted": MessageStatus.INTERRUPTED,
}


@dataclass(frozen=True)
class History:
    """The turn's new model messages, written to the row."""

    messages: list[dict[str, Any]]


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


@dataclass(frozen=True)
class ToolReturn:
    """A tool call's whole return, stored on its part and never streamed.

    The wire's ``tool-result`` carries the preview summary only; the Context
    tab's call detail (``session.find_tool_call``) reads this off the row.
    """

    id: str
    result: Any


type TurnSignal = (
    History | DelegationEnd | TitleProposed | Compacted | NewPart | ToolReturn
)


def place(parts: Sequence[MessagePart], part: MessagePart) -> int:
    """The index ``part`` takes, its identity twin's or else the end."""
    for i, existing in enumerate(parts):
        if (
            (
                isinstance(part, ChartPart)
                and isinstance(existing, ChartPart)
                and existing.directive == part.directive
            )
            or (
                isinstance(part, ReportRefPart)
                and isinstance(existing, ReportRefPart)
                and existing.report_id == part.report_id
            )
            or (
                isinstance(part, ChartRefPart)
                and isinstance(existing, ChartRefPart)
                and existing.entry_id == part.entry_id
            )
            or (
                isinstance(part, QuestionPart)
                and isinstance(existing, QuestionPart)
                and existing.id == part.id
            )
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


def apply_title(
    db: Session, session_id: uuid.UUID, proposed: TitleProposed
) -> TitleEvent | None:
    """Write the proposed names through their guards, inside the caller's
    transaction. The event to log, or None when neither write landed."""
    session = db.get(AgentSession, session_id)
    assert session is not None  # noqa: S101 - the locked row's FK
    applied_session = (
        apply_generated_title(db, session_id, proposed.session_title, commit=False)
        if proposed.session_title is not None
        else None
    )
    applied_project = (
        apply_generated_project_name(
            db, session.project_id, proposed.project_name, commit=False
        )
        if proposed.project_name is not None
        else None
    )
    if applied_session is None and applied_project is None:
        return None
    return TitleEvent(
        session_title=applied_session,
        project_name=applied_project,
        project_id=session.project_id,
    )


def _dump(
    parts: Sequence[MessagePart],
    results: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """The stored blob: the parts, each tool call with its whole return when
    one came back, and the failed turn's error line when there is one."""
    stored = AgentMessageParts(parts=list(parts), error=error).model_dump(mode="json")
    if error is None:
        del stored["error"]
    if results:
        for part in stored["parts"]:
            if part["type"] == "tool-call" and part["id"] in results:
                part["result"] = results[part["id"]]
    return stored


def finalize_row(
    db: Session,
    row: AgentMessage,
    status: MessageStatus,
    parts: list[MessagePart],
    *,
    results: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> tuple[bool, ChangeCardPart | None]:
    """Settle the locked row with ``parts`` plus the snapshot's change card.

    ``results`` are the tool calls' whole returns by call id, ``error`` the
    failed turn's line, stored so a reload shows the same one.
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
    stored = _dump(parts, results, error)
    # Sessions here do not autoflush, and the guarded UPDATE must land last.
    db.flush()
    won = settle_message(
        db,
        row.id,
        status,
        parts=stored,
        parts_seq=row.parts_seq,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        model_messages=row.model_messages,
        compact_summary=row.compact_summary,
    )
    if won and status is MessageStatus.COMPLETE:
        record_loads(db, row.session_id, stored["parts"], row.created_at)
    return won, card


def _lock_row(db: Session, message_id: uuid.UUID) -> AgentMessage | None:
    return db.scalars(
        select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
    ).one_or_none()


@dataclass(frozen=True)
class _Entry:
    """One numbered put: the item as given and the wire event it logs, if any."""

    seq: int
    item: WireEvent | TurnSignal
    wire: WireEvent | None


@dataclass
class _Flushed:
    """What a flush's locked transaction decided, for the post-commit appends."""

    after_commit: list[LogEntry] = field(default_factory=list)


def _logged(entries: Sequence[_Entry]) -> list[LogEntry]:
    return [LogEntry(e.seq, e.wire) for e in entries if e.wire is not None]


class TurnSink:
    """The one fold over a turn's message, numbering events and persisting the parts."""

    def __init__(
        self,
        log: TurnLog,
        message_id: uuid.UUID,
        *,
        parts: Sequence[MessagePart],
        window: float = 0.075,
    ) -> None:
        self._log = log
        self._message_id = message_id
        self._window = window
        self._parts: list[MessagePart] = list(parts)
        # Tool calls' whole returns by call id, stored beside their parts.
        self._results: dict[str, Any] = {}
        # The last failure's message, the failed turn's stored error line.
        self._error: str | None = None
        self._entries: list[_Entry] = []
        self._flushed = 0
        # Set before a flush awaits, so text merges only above it.
        self._sent_max = 0
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.gone = asyncio.Event()

    def put(self, event: WireEvent | TurnSignal) -> None:
        """Number ``event``, fold it into the parts and queue it for the next flush."""
        wire: WireEvent | None
        match event:
            case SnapshotEvent() | TitleEvent() | DoneEvent() | PartEvent():
                msg = f"{event.event} is written by the sink, not put"
                raise ValueError(msg)
            case TextDeltaEvent():
                self._put_delta(event)
                return
            case NewPart(part=part):
                index = place(self._parts, part)
                self._set(index, part)
                wire = PartEvent(index=index, part=part)
            case Compacted():
                marker = CompactionPart(type="compaction")
                self._set(len(self._parts), marker)
                wire = PartEvent(index=len(self._parts) - 1, part=marker)
            case ToolResultEvent():
                self._fill_summary(event)
                wire = event
            case FailureEvent():
                self._error = event.message
                wire = event
            case UsageEvent() | BoardEvent():
                wire = event
            case ToolReturn():
                self._results[event.id] = event.result
                wire = None
            case History() | DelegationEnd() | TitleProposed():
                wire = None
            case _:
                assert_never(event)
        self._queue(event, wire)

    def _queue(self, item: WireEvent | TurnSignal, wire: WireEvent | None) -> None:
        self._entries.append(_Entry(len(self._entries) + 1, item, wire))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._pump())

    def _set(self, index: int, part: MessagePart) -> None:
        if index == len(self._parts):
            self._parts.append(part)
        else:
            self._parts[index] = part

    def _put_delta(self, event: TextDeltaEvent) -> None:
        last = self._entries[-1] if self._entries else None
        if (
            last is not None
            and isinstance(last.item, TextDeltaEvent)
            and last.seq > self._sent_max
        ):
            merged = TextDeltaEvent(delta=last.item.delta + event.delta)
            self._entries[-1] = _Entry(last.seq, merged, merged)
        else:
            self._queue(event, event)
        tail = self._parts[-1] if self._parts else None
        if isinstance(tail, TextPart):
            self._parts[-1] = TextPart(type="text", text=tail.text + event.delta)
        else:
            self._parts.append(TextPart(type="text", text=event.delta))

    def _fill_summary(self, event: ToolResultEvent) -> None:
        for i, existing in enumerate(self._parts):
            if isinstance(existing, ToolCallPart) and existing.id == event.id:
                self._parts[i] = existing.model_copy(update={"summary": event.summary})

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
        results = dict(self._results)
        self._sent_max = taken
        first_title = next(
            (i for i, e in enumerate(batch) if isinstance(e.item, TitleProposed)),
            len(batch),
        )
        await self._log.append(self._message_id, _logged(batch[:first_title]))

        flushed = await asyncio.to_thread(
            self._commit, parts, results, batch, batch[first_title:], outcome, taken
        )
        if flushed is None:
            self.gone.set()
            return False
        self._flushed = taken
        await self._log.append(self._message_id, flushed.after_commit)
        return True

    def _commit(
        self,
        parts: list[MessagePart],
        results: dict[str, Any],
        batch: list[_Entry],
        tail: list[_Entry],
        outcome: Outcome | None,
        last_seq: int,
    ) -> _Flushed | None:
        """The locked transaction of one flush, None when the row is gone or settled."""
        with new_session() as db:
            row = _lock_row(db, self._message_id)
            if row is None or row.status not in OPEN_STATUSES:
                # Gone or settled elsewhere: the turn is over, its job still closes.
                db.rollback()
                jobs.mark_done(db, "turn", self._message_id)
                db.commit()
                return None
            flushed = _Flushed(after_commit=_logged(tail))
            for entry in batch:
                title = self._apply(db, row, entry.item)
                if title is not None:
                    flushed.after_commit.append(LogEntry(entry.seq, title))
            flushed.after_commit.sort(key=lambda e: e.seq)

            if batch:
                row.parts_seq = batch[-1].seq
                row.parts = _dump(parts, results)
            if outcome is not None:
                error = self._error if outcome == "error" else None
                won, card = finalize_row(
                    db, row, FINALS[outcome], parts, results=results, error=error
                )
                if not won:
                    db.rollback()
                    jobs.mark_done(db, "turn", self._message_id)
                    db.commit()
                    return None
                jobs.mark_done(db, "turn", row.id)
                if card is not None:
                    flushed.after_commit.append(
                        LogEntry(last_seq + 1, PartEvent(index=len(parts), part=card))
                    )
                flushed.after_commit.append(
                    LogEntry(last_seq + 2, DoneEvent(outcome=outcome))
                )
            db.commit()
            return flushed

    @staticmethod
    def _apply(
        db: Session, row: AgentMessage, item: WireEvent | TurnSignal
    ) -> TitleEvent | None:
        """Write one entry to the locked row, returning the title to log, if any."""
        match item:
            case History():
                row.model_messages = item.messages
            case Compacted():
                row.compact_summary = item.summary
            case UsageEvent():
                row.input_tokens = item.input_tokens
                row.output_tokens = item.output_tokens
                row.cache_read_tokens = item.cache_read_tokens
                row.cache_write_tokens = item.cache_write_tokens
            case DelegationEnd():
                db.add(_run_from(item, row.session_id, row.id))
            case TitleProposed():
                return apply_title(db, row.session_id, item)
            case (
                TextDeltaEvent()
                | PartEvent()
                | ToolResultEvent()
                | FailureEvent()
                | NewPart()
                | ToolReturn()
                | SnapshotEvent()
                | DoneEvent()
                | TitleEvent()
                | BoardEvent()
            ):
                pass
            case _:
                assert_never(item)
        return None


def interrupt_turn(db: Session, message_id: uuid.UUID) -> bool:
    """Settle an open turn INTERRUPTED with its parts kept, and close its job.

    True when this call won the row. Never commits.
    """
    won = settle_message(db, message_id, MessageStatus.INTERRUPTED)
    jobs.mark_done(db, "turn", message_id)
    return won


def _fail(message_id: uuid.UUID, error: str) -> bool:
    """Settle the row ERROR with ``error`` stored and close its job, True when
    the closing is to be logged."""
    with new_session() as db:
        row = _lock_row(db, message_id)
        # A row already ERROR was settled by a refusing claim, which left the log empty.
        already_error = row is not None and row.status == MessageStatus.ERROR
        won = False
        if row is not None:
            # The stored parts keep their tool returns: patch the blob, not a re-dump.
            stored = dict(row.parts) if isinstance(row.parts, dict) else {}
            blob = {"version": 1, "parts": stored.get("parts", []), "error": error}
            won = settle_message(db, message_id, MessageStatus.ERROR, parts=blob)
        if not won:
            db.rollback()
        # Gone or settled elsewhere: the turn is over, its job still closes.
        jobs.mark_done(db, "turn", message_id)
        db.commit()
    return won or already_error


async def announce_cancelled(log: TurnLog, message_ids: list[uuid.UUID]) -> None:
    """End the streams of turns cancelled before any worker claimed them."""
    for message_id in message_ids:
        await log.append(message_id, [LogEntry(1, DoneEvent(outcome="cancelled"))])


async def fail_turn(log: TurnLog, message_id: uuid.UUID, failure: FailureEvent) -> None:
    """Settle a turn ERROR through the guard, close its job and tell its viewers."""
    if await asyncio.to_thread(_fail, message_id, failure.message):
        await log.append(
            message_id,
            [LogEntry(1, failure), LogEntry(2, DoneEvent(outcome="error"))],
        )
