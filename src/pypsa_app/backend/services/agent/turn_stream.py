"""The viewer's SSE stream of a turn, read from the turn log.

Any api replica can serve it: the log carries the live tail and the message
row the parts folded so far. A fresh join gets a snapshot of those parts
followed by the log after ``parts_seq``; a reconnect resumes after its
``Last-Event-ID``. The stream ends after ``done``.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.agent import AgentMessageParts
from pypsa_app.backend.schemas.turn_events import DoneEvent, Outcome, SnapshotEvent
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.turn_log import (
    LogEntry,
    LogFrame,
    TurnLog,
    frame_of,
)

SSE_WAIT = 15.0
"""Seconds one log wait blocks before the stream re-checks the row."""

_OUTCOMES: dict[MessageStatus, Outcome] = {
    MessageStatus.COMPLETE: "complete",
    MessageStatus.ERROR: "error",
    MessageStatus.CANCELLED: "cancelled",
    MessageStatus.INTERRUPTED: "interrupted",
}


@dataclass(frozen=True)
class _Row:
    status: MessageStatus
    parts: AgentMessageParts
    parts_seq: int

    @property
    def settled(self) -> bool:
        return self.status not in OPEN_STATUSES


def _read_row(message_id: uuid.UUID) -> _Row | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None:
            return None
        return _Row(
            row.status,
            AgentMessageParts.model_validate(row.parts or {}),
            row.parts_seq,
        )


def _sse(frame: LogFrame, *, with_id: bool = True) -> str:
    head = f"id: {frame.seq}\n" if with_id else ""
    return f"{head}event: {frame.event}\ndata: {frame.data}\n\n"


def _done(outcome: Outcome) -> str:
    """The synthetic ``done`` of a turn whose log holds none, carrying no id."""
    return _sse(frame_of(LogEntry(0, DoneEvent(outcome=outcome))), with_id=False)


def _row_outcome(row: _Row | None) -> Outcome:
    """How a turn whose log lost its ``done`` ended: by its row, cancelled if gone."""
    return _OUTCOMES.get(row.status, "cancelled") if row is not None else "cancelled"


async def turn_sse(
    log: TurnLog, message_id: uuid.UUID, last_event_id: int | None
) -> AsyncIterator[str]:
    """Yield the turn's SSE frames until ``done``.

    Without a ``last_event_id`` cursor, an open row opens with a ``snapshot`` of its
    parts and a settled row replays the log after them, or a synthetic ``done``
    carrying the row's terminal status.
    """
    cursor = last_event_id
    if cursor is None:
        row = await asyncio.to_thread(_read_row, message_id)
        if row is None:
            yield _done("cancelled")
            return
        if row.settled:
            # The log after parts_seq carries what the parts do not (failure,
            # title); with no done logged, the row's status ends the stream.
            for frame in await log.read_after(message_id, row.parts_seq):
                yield _sse(frame)
                if frame.event == "done":
                    return
            yield _done(_row_outcome(row))
            return
        snapshot = SnapshotEvent(parts=row.parts.parts)
        yield _sse(LogFrame(row.parts_seq, "snapshot", snapshot.model_dump_json()))
        cursor = row.parts_seq

    while True:
        frames = await log.wait_after(message_id, cursor, SSE_WAIT)
        if frames:
            for frame in frames:
                yield _sse(frame)
                cursor = frame.seq
                if frame.event == "done":
                    return
            continue
        row = await asyncio.to_thread(_read_row, message_id)
        if row is None or row.settled:
            # A last read closes the race with an append that landed after
            # the empty wait but before the row read.
            for frame in await log.read_after(message_id, cursor):
                yield _sse(frame)
                if frame.event == "done":
                    return
            yield _done(_row_outcome(row))
            return
        yield ": keepalive\n\n"
