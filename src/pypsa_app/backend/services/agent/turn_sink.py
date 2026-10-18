"""The in-process half of a turn: the event fold, the sink and the terminal writes.

``TurnSink`` numbers a turn's events, appends them to the turn log (what viewers
tail), folds closed parts into the message row at part boundaries and settles
the row with its job on ``finish``. ``fold_parts`` is the pure event-to-parts
fold. ``fail_turn`` is the terminal path for a turn that never started and
``interrupt_turn`` the one for a turn whose worker died mid-stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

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
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

OUTCOMES = Literal["complete", "error", "cancelled", "interrupted"]

# Event name -> (part type, fields copied from the event data). These events
# all just wrap a tool's back-channel reference into a display part.
REF_PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "chart": ("chart", ("project_id", "definition", "title", "directive")),
    "report-ref": ("report-ref", ("report_id", "name")),
}
# Event name -> the key identifying the document it points at. A repeat
# event with the same key replaces the earlier part.
REF_KEYS = {
    "chart": "directive",
    "report-ref": "report_id",
}

# Events that close the open text part, so persisting through one is safe.
BOUNDARY_EVENTS = frozenset(
    {"tool-call", "tool-result", "change-card", "compaction", *REF_PARTS}
)
# Events no viewer reads, so they never enter the log.
UNLOGGED = frozenset({"history", "delegation-start", "delegation-end"})
FINALS = {
    "complete": MessageStatus.COMPLETE,
    "error": MessageStatus.ERROR,
    "cancelled": MessageStatus.CANCELLED,
    "interrupted": MessageStatus.INTERRUPTED,
}


def _tool_call_part(data: dict[str, Any]) -> dict[str, Any]:
    part: dict[str, Any] = {
        "type": "tool-call",
        "id": data.get("id", ""),
        "name": data.get("name", ""),
        "args": data.get("args", {}),
        "summary": "",
    }
    for key in ("agent", "parent_id"):
        if key in data:
            part[key] = data[key]
    return part


def _fold_ref(out: list[dict[str, Any]], entry: LogEntry) -> None:
    """Append a `REF_PARTS` chip, replacing the part sharing its document key."""
    part_type, fields = REF_PARTS[entry.event]
    ref = {"type": part_type} | {f: entry.data.get(f, "") for f in fields}
    key = REF_KEYS.get(entry.event)
    if key is not None:
        for i, existing in enumerate(out):
            if existing["type"] == part_type and existing.get(key) == ref.get(key):
                out[i] = ref
                return
    out.append(ref)


def fold_parts(
    parts: list[dict[str, Any]], entries: Sequence[LogEntry]
) -> list[dict[str, Any]]:
    """Fold ``entries`` into ``parts``, returning a new list and leaving the
    input and its part dicts untouched.

    Adjacent text deltas merge, a tool-result fills its tool-call's summary by
    id, a reference event appends (or replaces the part sharing its
    ``directive``/``report_id``), the change card appends, and a compaction
    appends a bare marker.
    """
    out = list(parts)
    for entry in entries:
        data = entry.data
        if entry.event == "text-delta":
            delta = data.get("delta", "")
            if out and out[-1]["type"] == "text":
                out[-1] = {**out[-1], "text": out[-1]["text"] + delta}
            else:
                out.append({"type": "text", "text": delta})
        elif entry.event == "tool-call":
            out.append(_tool_call_part(data))
        elif entry.event == "tool-result":
            for i, existing in enumerate(out):
                if existing["type"] == "tool-call" and existing["id"] == data.get("id"):
                    out[i] = {**existing, "summary": data.get("summary", "")}
        elif entry.event in REF_PARTS:
            _fold_ref(out, entry)
        elif entry.event == "change-card":
            out.append(dict(data) | {"type": "change-card"})
        elif entry.event == "compaction":
            out.append({"type": "compaction"})
    return out


def snapshot_turn(
    db: Session, session_id: uuid.UUID, message_id: uuid.UUID
) -> dict[str, Any] | None:
    """Snapshot the workflow tree at turn end, store its SHA, and diff to a card.

    Works on the caller's session and never commits, so the snapshot lands in
    the caller's transaction. Degrades to a no-op (returns None) when the
    session has no project or no local workflow clone. Stores the snapshot on
    the message either way, but only returns a change-card dict when the tree
    moved from the previous turn's base.
    """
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

    return {
        "type": "change-card",
        "files": [
            {
                "path": f.path,
                "status": f.status,
                "additions": f.additions,
                "deletions": f.deletions,
            }
            for f in files
        ],
        "from_tree": from_tree,
        "to_tree": to_tree,
    }


def _as_naive_utc(value: Any) -> datetime:
    """A naive UTC datetime from an ISO string or epoch number, now if unusable."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return utcnow()
        return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC).replace(tzinfo=None)
    return utcnow()


def _run_from(
    event: LogEntry, session_id: uuid.UUID, message_id: uuid.UUID
) -> AgentRun:
    data = event.data
    usage = data.get("usage") or {}
    return AgentRun(
        session_id=session_id,
        message_id=message_id,
        call_id=data.get("id"),
        agent=data.get("agent", ""),
        parent_call_id=data.get("parent_id"),
        input=data.get("input"),
        output=data.get("output"),
        status=data.get("status", "failed"),
        error=data.get("error"),
        requests=usage.get("requests", 0),
        input_tokens=usage.get("input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        cache_read_tokens=usage.get("cache_read_tokens", 0),
        cache_write_tokens=usage.get("cache_write_tokens", 0),
        started_at=_as_naive_utc(data.get("started_at")),
        finished_at=utcnow(),
    )


def apply_title(
    db: Session, session_id: uuid.UUID, data: dict[str, Any]
) -> dict[str, Any] | None:
    """Write the proposed names through their guards, inside the caller's
    transaction. The event to log, or None when neither write landed."""
    session = db.get(AgentSession, session_id)
    assert session is not None  # noqa: S101 - the locked row's FK
    title = data.get("session_title")
    name = data.get("project_name")
    applied_session = (
        apply_generated_title(db, session_id, title, commit=False)
        if isinstance(title, str)
        else None
    )
    applied_project = (
        apply_generated_project_name(db, session.project_id, name, commit=False)
        if isinstance(name, str)
        else None
    )
    if applied_session is None and applied_project is None:
        return None
    return {
        "session_title": applied_session,
        "project_name": applied_project,
        "project_id": str(session.project_id),
    }


def apply_event(
    db: Session,
    row: AgentMessage,
    entry: LogEntry,
    after_commit: list[LogEntry],
) -> None:
    """The row-side effect of one event that is not a part."""
    if entry.event == "history":
        row.model_messages = entry.data.get("messages")
    elif entry.event == "compaction":
        row.compact_summary = entry.data["summary"]
    elif entry.event == "usage":
        row.input_tokens = entry.data.get("input_tokens")
        row.output_tokens = entry.data.get("output_tokens")
        row.cache_read_tokens = entry.data.get("cache_read_tokens")
        row.cache_write_tokens = entry.data.get("cache_write_tokens")
    elif entry.event == "delegation-end":
        db.add(_run_from(entry, row.session_id, row.id))
    elif entry.event == "title":
        title = apply_title(db, row.session_id, entry.data)
        if title is not None:
            after_commit.append(LogEntry(entry.seq, "title", title))


def fold_pending(
    row: AgentMessage,
    log_entries: list[LogEntry],
    fresh: list[LogEntry],
    *,
    closing: bool,
) -> list[dict[str, Any]] | None:
    """Fold the entries above ``parts_seq`` into the row's parts.

    Through the last part boundary, or all of them when ``closing`` (a title
    in the batch counts as one, since its post-commit append may fail and the
    text behind it would then reach neither log nor parts), so otherwise the
    trailing open text stays in the log. The folded parts, None when nothing
    was folded.
    """
    # The batch's own events too, so a log that lost them still folds.
    pending = {e.seq: e for e in log_entries if e.seq > row.parts_seq} | {
        e.seq: e for e in fresh if e.seq > row.parts_seq and e.event not in UNLOGGED
    }
    ordered = [pending[s] for s in sorted(pending)]
    if not closing:
        boundary = max(
            (i for i, e in enumerate(ordered) if e.event in BOUNDARY_EVENTS),
            default=-1,
        )
        ordered = ordered[: boundary + 1]
    if not ordered:
        return None
    stored = row.parts or {}
    base = stored.get("parts", []) if isinstance(stored, dict) else []
    parts = fold_parts(base, ordered)
    row.parts = {"version": 1, "parts": parts}
    row.parts_seq = ordered[-1].seq
    return parts


def finalize_row(
    db: Session,
    row: AgentMessage,
    status: MessageStatus,
    parts: list[dict[str, Any]] | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Settle the locked row with its parts, the snapshot's change card included.

    ``parts`` None keeps the stored ones. Returns whether the guard won and the
    card appended, if any. Never commits.
    """
    if parts is None:
        stored = row.parts or {}
        parts = list(stored.get("parts", [])) if isinstance(stored, dict) else []
    card: dict[str, Any] | None = None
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
    # Sessions here do not autoflush, and the guarded UPDATE must land last.
    db.flush()
    won = settle_message(
        db,
        row.id,
        status,
        parts={"version": 1, "parts": parts},
        parts_seq=row.parts_seq,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        model_messages=row.model_messages,
        compact_summary=row.compact_summary,
    )
    if won and status is MessageStatus.COMPLETE:
        record_loads(db, row.session_id, parts, row.created_at)
    return won, card


def _lock_row(db: Session, message_id: uuid.UUID) -> AgentMessage | None:
    return db.scalars(
        select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
    ).one_or_none()


@dataclass
class _Flushed:
    """What a flush's locked transaction decided, for the post-commit appends."""

    after_commit: list[LogEntry] = field(default_factory=list)


class TurnSink:
    """Numbers a turn's events and persists them until ``finish``.

    ``put`` is called from the turn's coroutine and never blocks: a flush task
    drains the queue every ``window`` seconds, appending to the log and folding
    into the row. ``gone`` is set when a flush finds the row deleted or settled
    by someone else (a Stop), the signal for the turn to stop.
    """

    def __init__(
        self, log: TurnLog, message_id: uuid.UUID, *, window: float = 0.075
    ) -> None:
        self._log = log
        self._message_id = message_id
        self._window = window
        self._entries: list[LogEntry] = []
        self._flushed = 0
        # Highest seq a flush has taken, set before it awaits, so text merges
        # only above it, never into an in-flight event.
        self._sent_max = 0
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.gone = asyncio.Event()

    def put(self, event: str, data: dict[str, Any]) -> None:
        """Queue the next numbered event, merging adjacent text deltas."""
        last = self._entries[-1] if self._entries else None
        if (
            last is not None
            and event == "text-delta"
            and last.event == "text-delta"
            and last.seq > self._sent_max
            and set(data) == {"delta"} == set(last.data)
        ):
            self._entries[-1] = LogEntry(
                last.seq, "text-delta", {"delta": last.data["delta"] + data["delta"]}
            )
            return
        self._entries.append(LogEntry(len(self._entries) + 1, event, dict(data)))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._pump())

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

    async def finish(self, outcome: OUTCOMES) -> bool:
        """Flush the rest, snapshot, settle the row and its job in one commit.

        True once the row settled. False when it was gone or already settled.
        """
        await self._halt()
        async with self._lock:
            return await self._flush(outcome)

    async def aclose(self) -> None:
        """Stop the flush task without a terminal write."""
        await self._halt()

    async def _flush(self, outcome: OUTCOMES | None) -> bool:
        if self.gone.is_set():
            return False
        taken = len(self._entries)
        batch = self._entries[self._flushed : taken]
        self._sent_max = taken
        loggable = [e for e in batch if e.event not in UNLOGGED]
        first_title = next(
            (i for i, e in enumerate(loggable) if e.event == "title"), None
        )
        head = loggable if first_title is None else loggable[:first_title]
        tail = [] if first_title is None else loggable[first_title:]
        await self._log.append(self._message_id, head)

        flushed = await asyncio.to_thread(
            self._commit, self._entries[:taken], batch, tail, outcome
        )
        if flushed is None:
            self.gone.set()
            return False
        self._flushed = taken
        if flushed.after_commit:
            await self._log.append(self._message_id, flushed.after_commit)
        return True

    def _commit(
        self,
        entries: list[LogEntry],
        batch: list[LogEntry],
        tail: list[LogEntry],
        outcome: OUTCOMES | None,
    ) -> _Flushed | None:
        """The locked transaction of one flush. None when the row is gone or settled.

        ``tail`` is the batch's loggable events from the first title on, appended
        after the commit since the log's seq order would otherwise drop the title.
        """
        last_seq = entries[-1].seq if entries else 0
        with new_session() as db:
            row = _lock_row(db, self._message_id)
            if row is None or row.status not in OPEN_STATUSES:
                # Gone or settled elsewhere: the turn is over, its job still closes.
                db.rollback()
                jobs.mark_done(db, "turn", self._message_id)
                db.commit()
                return None
            flushed = _Flushed()
            for entry in batch:
                apply_event(db, row, entry, flushed.after_commit)
            # A title is applied above, so the rest of the tail waits behind it.
            flushed.after_commit += [e for e in tail if e.event != "title"]
            flushed.after_commit.sort(key=lambda e: e.seq)

            parts = fold_pending(
                row, [], entries, closing=outcome is not None or bool(tail)
            )
            if outcome is not None:
                won, card = finalize_row(db, row, FINALS[outcome], parts)
                if not won:
                    db.rollback()
                    jobs.mark_done(db, "turn", self._message_id)
                    db.commit()
                    return None
                jobs.mark_done(db, "turn", row.id)
                if card is not None:
                    flushed.after_commit.append(
                        LogEntry(last_seq + 1, "change-card", card)
                    )
                flushed.after_commit.append(LogEntry(last_seq + 2, "done", {}))
            db.commit()
            return flushed


def interrupt_turn(db: Session, message_id: uuid.UUID) -> bool:
    """Settle an open turn INTERRUPTED with its parts kept, and close its job.

    True when this call won the row. Never commits.
    """
    won = settle_message(db, message_id, MessageStatus.INTERRUPTED)
    jobs.mark_done(db, "turn", message_id)
    return won


def _fail(message_id: uuid.UUID, kind: str, message: str) -> list[LogEntry]:
    with new_session() as db:
        row = _lock_row(db, message_id)
        # A row already ERROR was settled by the claim that refused it, which
        # left the log for this to fill.
        already_error = row is not None and row.status == MessageStatus.ERROR
        won = row is not None and settle_message(db, message_id, MessageStatus.ERROR)
        if not won:
            db.rollback()
        # Gone or settled elsewhere: the turn is over, its job still closes.
        jobs.mark_done(db, "turn", message_id)
        db.commit()
    if not won and not already_error:
        return []
    return [
        LogEntry(1, "error", {"kind": kind, "message": message}),
        LogEntry(2, "done", {}),
    ]


async def fail_turn(
    log: TurnLog, message_id: uuid.UUID, kind: str, message: str
) -> None:
    """Settle a turn ERROR through the guard, close its job and tell its viewers.

    The error and ``done`` take seqs 1 and 2 and reach the log only once the
    row has committed. A row already settled (other than ERROR, which a refusing
    claim settled without logging) or gone is left alone.
    """
    entries = await asyncio.to_thread(_fail, message_id, kind, message)
    if entries:
        await log.append(message_id, entries)
