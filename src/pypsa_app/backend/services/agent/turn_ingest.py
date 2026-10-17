"""Push ingestion: the api's half of a turn the agent runs on its own.

The agent pushes numbered event batches. ``ingest_push`` appends them to the
turn log (what viewers tail), folds closed parts into the message row at part
boundaries, and settles the row on a final batch. ``acked_seq`` is the
idempotency key: a resend is dropped, a gap is answered with the old ack so the
agent resends from there. ``fold_parts`` is the pure event-to-parts fold.
``fail_turn`` is the api's own terminal path for a turn that never started.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import has_workflow
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    MessageStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.errors import TurnGoneError
from pypsa_app.backend.services.agent.session import apply_generated_title
from pypsa_app.backend.services.agent.skills import record_loads
from pypsa_app.backend.services.agent.status import settle_message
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

# Event name -> (part type, fields copied from the event data). These events
# all just wrap a tool's back-channel reference into a display part.
REF_PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "figure": ("figure", ("figure_id", "name", "caption", "media_type")),
    "plot": ("plot", ("kind", "network", "params", "directive")),
    "custom-figure": (
        "custom-figure",
        ("figure_id", "project_id", "title", "directive"),
    ),
    "chart": ("chart", ("project_id", "definition", "title", "directive")),
    "report-ref": ("report-ref", ("report_id", "name")),
}
# Event name -> the key identifying the document it points at. A repeat
# event with the same key replaces the earlier part.
REF_KEYS = {
    "figure": "figure_id",
    "custom-figure": "figure_id",
    "chart": "directive",
    "report-ref": "report_id",
}

# Events that close the open text part, so persisting through one is safe.
_BOUNDARY_EVENTS = frozenset({"tool-call", "tool-result", "change-card", *REF_PARTS})
# Events no viewer reads, so they never enter the log.
_UNLOGGED = frozenset({"history", "delegation-start", "delegation-end"})
_FINALS = {
    "complete": MessageStatus.COMPLETE,
    "error": MessageStatus.ERROR,
    "cancelled": MessageStatus.CANCELLED,
}


def _streamed(entry: LogEntry) -> LogEntry:
    """The entry as a viewer sees it: a tool result without its whole return.

    The full return is folded onto the message part (``fold_parts``) and
    served by the call-detail route alone, so the log, which viewers tail,
    carries the preview summary only.
    """
    if entry.event == "tool-result" and "result" in entry.data:
        data = {k: v for k, v in entry.data.items() if k != "result"}
        return LogEntry(entry.seq, entry.event, data)
    return entry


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
    ``directive``/``report_id``), and the change card appends.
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
                    updated = {**existing, "summary": data.get("summary", "")}
                    # The whole return, for the Context tab's call detail. The
                    # message list's schema drops it, so only the call route
                    # serves it.
                    if "result" in data:
                        updated["result"] = data["result"]
                    out[i] = updated
        elif entry.event in REF_PARTS:
            _fold_ref(out, entry)
        elif entry.event == "change-card":
            out.append(dict(data) | {"type": "change-card"})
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


@dataclass(frozen=True)
class _RowState:
    status: MessageStatus
    acked_seq: int
    parts_seq: int
    cancel_requested: bool


@dataclass
class _Outcome:
    """What the locked transaction decided, for the post-commit appends."""

    ack: PushAck
    after_commit: list[LogEntry] = field(default_factory=list)


def _read_state(message_id: uuid.UUID) -> _RowState | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None:
            return None
        return _RowState(
            MessageStatus(row.status),
            row.acked_seq,
            row.parts_seq,
            row.cancel_requested,
        )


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


def _apply_title(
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


def _apply_event(
    db: Session, row: AgentMessage, entry: LogEntry, outcome: _Outcome
) -> None:
    """The row-side effect of one event that is not a part."""
    if entry.event == "history":
        row.model_messages = entry.data.get("messages")
    elif entry.event == "usage":
        row.input_tokens = entry.data.get("input_tokens")
        row.output_tokens = entry.data.get("output_tokens")
        row.cache_read_tokens = entry.data.get("cache_read_tokens")
        row.cache_write_tokens = entry.data.get("cache_write_tokens")
    elif entry.event == "delegation-end":
        db.add(_run_from(entry, row.session_id, row.id))
    elif entry.event == "title":
        title = _apply_title(db, row.session_id, entry.data)
        if title is not None:
            outcome.after_commit.append(LogEntry(entry.seq, "title", title))


def _fold_pending(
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
        e.seq: e for e in fresh if e.seq > row.parts_seq and e.event not in _UNLOGGED
    }
    ordered = [pending[s] for s in sorted(pending)]
    if not closing:
        boundary = max(
            (i for i, e in enumerate(ordered) if e.event in _BOUNDARY_EVENTS),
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


def _commit_push(
    message_id: uuid.UUID,
    batch: PushBatch,
    fresh: list[LogEntry],
    tail: list[LogEntry],
    log_entries: list[LogEntry],
) -> _Outcome | None:
    """The locked transaction of one push. None when the row is gone.

    ``fresh`` is every batch event above the pre-lock ack, ``tail`` its
    loggable events from the first title on (appended after the commit, since
    the log's seq order would otherwise drop the title), ``log_entries`` what
    the log held above ``parts_seq``.
    """
    with new_session() as db:
        row = db.scalars(
            select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
        ).one_or_none()
        if row is None:
            return None
        last_seq = batch.events[-1].seq if batch.events else 0
        if row.status != MessageStatus.STREAMING:
            return _Outcome(
                PushAck(acked_seq=max(row.acked_seq, last_seq), cancel=True)
            )

        locked_ack = row.acked_seq
        fresh = [e for e in fresh if e.seq > locked_ack]
        tail = [e for e in tail if e.seq > locked_ack]
        row.heartbeat_at = db_now()
        outcome = _Outcome(PushAck(acked_seq=locked_ack, cancel=row.cancel_requested))

        for entry in fresh:
            _apply_event(db, row, entry, outcome)
        # Title is handled above, so the rest of the tail waits behind it.
        outcome.after_commit += [e for e in tail if e.event != "title"]
        outcome.after_commit.sort(key=lambda e: e.seq)

        final = batch.final
        parts = _fold_pending(
            row, log_entries, fresh, closing=final is not None or bool(tail)
        )

        row.acked_seq = max(locked_ack, last_seq)
        outcome.ack = PushAck(acked_seq=row.acked_seq, cancel=row.cancel_requested)

        error = _error_line(log_entries, fresh) if final == "error" else None
        if final is not None and not _finalize(
            db, row, final, parts, outcome, error=error
        ):
            db.rollback()
            return _Outcome(PushAck(acked_seq=max(locked_ack, last_seq), cancel=True))
        db.commit()
        return outcome


def _error_line(log_entries: list[LogEntry], fresh: list[LogEntry]) -> str | None:
    """The last error event's message, the one line the chat shows for the
    failed turn, live and after a reload."""
    for entry in reversed([*log_entries, *fresh]):
        if entry.event == "error":
            message = entry.data.get("message")
            if isinstance(message, str) and message:
                return message
    return None


def _finalize(
    db: Session,
    row: AgentMessage,
    final: str,
    parts: list[dict[str, Any]] | None,
    outcome: _Outcome,
    *,
    error: str | None = None,
) -> bool:
    """Settle the locked row, snapshot included. False when the guard lost."""
    status = _FINALS[final]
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
    acked = row.acked_seq
    blob: dict[str, Any] = {"version": 1, "parts": parts}
    if error is not None:
        blob["error"] = error
    # Sessions here do not autoflush, and the guarded UPDATE must land last.
    db.flush()
    won = settle_message(
        db,
        row.id,
        status,
        parts=blob,
        parts_seq=row.parts_seq,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        model_messages=row.model_messages,
    )
    if not won:
        return False
    if status is MessageStatus.COMPLETE:
        record_loads(db, row.session_id, parts, row.created_at)
    if card is not None:
        outcome.after_commit.append(LogEntry(acked + 1, "change-card", card))
    outcome.after_commit.append(LogEntry(acked + 2, "done", {}))
    outcome.ack = PushAck(acked_seq=acked, cancel=row.cancel_requested)
    return True


async def ingest_push(log: TurnLog, message_id: uuid.UUID, batch: PushBatch) -> PushAck:
    """Take one pushed batch: log it, fold and persist, and answer with the ack.

    Raises ``TurnGoneError`` when the row is gone. A settled row drops the
    events and acks with ``cancel`` so the agent stops. A batch starting past
    ``acked_seq + 1`` is a gap: acked at the old seq, nothing appended.
    """
    state = await asyncio.to_thread(_read_state, message_id)
    if state is None:
        raise TurnGoneError
    last_seq = batch.events[-1].seq if batch.events else 0
    if state.status != MessageStatus.STREAMING:
        return PushAck(acked_seq=max(state.acked_seq, last_seq), cancel=True)
    if batch.events and batch.events[0].seq > state.acked_seq + 1:
        return PushAck(acked_seq=state.acked_seq, cancel=state.cancel_requested)

    fresh = [
        LogEntry(e.seq, e.event, e.data)
        for e in batch.events
        if e.seq > state.acked_seq
    ]
    loggable = [_streamed(e) for e in fresh if e.event not in _UNLOGGED]
    first_title = next((i for i, e in enumerate(loggable) if e.event == "title"), None)
    head = loggable if first_title is None else loggable[:first_title]
    tail = [] if first_title is None else loggable[first_title:]
    await log.append(message_id, head)

    crosses = any(e.event in _BOUNDARY_EVENTS for e in fresh)
    log_entries: list[LogEntry] = []
    if crosses or tail or batch.final is not None:
        log_entries = await log.read_after(message_id, state.parts_seq)

    outcome = await asyncio.to_thread(
        _commit_push, message_id, batch, fresh, tail, log_entries
    )
    if outcome is None:
        raise TurnGoneError
    if outcome.after_commit:
        await log.append(message_id, outcome.after_commit)
    return outcome.ack


def _fail(message_id: uuid.UUID, kind: str, message: str) -> list[LogEntry]:
    with new_session() as db:
        row = db.scalars(
            select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
        ).one_or_none()
        if row is None:
            return []
        acked = row.acked_seq
        stored = row.parts or {}
        parts = list(stored.get("parts", [])) if isinstance(stored, dict) else []
        blob = {"version": 1, "parts": parts, "error": message}
        if not settle_message(db, message_id, MessageStatus.ERROR, parts=blob):
            db.rollback()
            return []
        db.commit()
    return [
        LogEntry(acked + 1, "error", {"kind": kind, "message": message}),
        LogEntry(acked + 2, "done", {}),
    ]


async def fail_turn(
    log: TurnLog, message_id: uuid.UUID, kind: str, message: str
) -> None:
    """Settle a turn ERROR through the guard and tell its viewers.

    The error and ``done`` take the seqs after the agent's last acked one, and
    reach the log only once the row has committed. A row already settled or
    gone is left alone.
    """
    entries = await asyncio.to_thread(_fail, message_id, kind, message)
    if entries:
        await log.append(message_id, entries)
