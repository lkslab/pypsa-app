"""Push ingestion: the api's half of a turn the agent runs on its own.

The agent pushes numbered event batches. ``ingest_push`` appends them to the
turn log (what viewers tail), folds closed parts into the message row at part
boundaries, and settles the row on a final batch. ``acked_seq`` is the
idempotency key: a resend is dropped, a gap is answered with the old ack so the
agent resends from there. The fold itself lives in ``turn_sink``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.services.agent.errors import TurnGoneError
from pypsa_app.backend.services.agent.turn_log import LogEntry, TurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    BOUNDARY_EVENTS,
    FINALS,
    UNLOGGED,
    apply_event,
    finalize_row,
    fold_pending,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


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
            apply_event(db, row, entry, outcome.after_commit)
        # Title is handled above, so the rest of the tail waits behind it.
        outcome.after_commit += [e for e in tail if e.event != "title"]
        outcome.after_commit.sort(key=lambda e: e.seq)

        final = batch.final
        parts = fold_pending(
            row, log_entries, fresh, closing=final is not None or bool(tail)
        )

        row.acked_seq = max(locked_ack, last_seq)
        outcome.ack = PushAck(acked_seq=row.acked_seq, cancel=row.cancel_requested)

        if final is not None and not _finalize(db, row, final, parts, outcome):
            db.rollback()
            return _Outcome(PushAck(acked_seq=max(locked_ack, last_seq), cancel=True))
        db.commit()
        return outcome


def _finalize(
    db: Session,
    row: AgentMessage,
    final: str,
    parts: list[dict[str, Any]] | None,
    outcome: _Outcome,
) -> bool:
    """Settle the locked row, snapshot included. False when the guard lost."""
    acked = row.acked_seq
    won, card = finalize_row(db, row, FINALS[final], parts)
    if not won:
        return False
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
    loggable = [e for e in fresh if e.event not in UNLOGGED]
    first_title = next((i for i, e in enumerate(loggable) if e.event == "title"), None)
    head = loggable if first_title is None else loggable[:first_title]
    tail = [] if first_title is None else loggable[first_title:]
    await log.append(message_id, head)

    crosses = any(e.event in BOUNDARY_EVENTS for e in fresh)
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
