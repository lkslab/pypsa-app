"""The viewer's SSE stream of a turn, read from the turn log.

Any api replica can serve it: the log carries the live tail and the message
row the parts folded so far. A fresh join gets a snapshot of those parts
followed by the log after ``parts_seq``; a reconnect resumes after its
``Last-Event-ID``. The stream ends after ``done``.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.turn_log import LogEntry, TurnLog

SSE_WAIT = 15.0
"""Seconds one log wait blocks before the stream re-checks the row."""


@dataclass(frozen=True)
class _Row:
    settled: bool
    parts: list[dict[str, Any]]
    parts_seq: int


def _read_row(message_id: uuid.UUID) -> _Row | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None:
            return None
        stored = row.parts if isinstance(row.parts, dict) else {}
        return _Row(
            row.status not in OPEN_STATUSES,
            list(stored.get("parts", [])),
            row.parts_seq,
        )


def _frame(seq: int | None, event: str, data: dict[str, Any]) -> str:
    head = f"id: {seq}\n" if seq is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"


def _entry_frame(entry: LogEntry) -> str:
    return _frame(entry.seq, entry.event, entry.data)


async def turn_sse(
    log: TurnLog, message_id: uuid.UUID, last_event_id: int | None
) -> AsyncIterator[str]:
    """Yield the turn's SSE frames until ``done``.

    ``last_event_id`` is the cursor a reconnecting client sends. Without one,
    an open (queued or streaming) row opens with a ``snapshot`` of its folded
    parts, and a settled row replays the log after its folded parts, or a bare ``done``
    when the log is gone.
    """
    cursor = last_event_id
    if cursor is None:
        row = await asyncio.to_thread(_read_row, message_id)
        if row is None:
            yield _frame(None, "done", {})
            return
        if row.settled:
            # The log after parts_seq carries what the parts do not (error,
            # title); an empty log falls back to a synthetic done.
            for entry in await log.read_after(message_id, row.parts_seq):
                yield _entry_frame(entry)
                if entry.event == "done":
                    return
            yield _frame(None, "done", {})
            return
        yield _frame(row.parts_seq, "snapshot", {"parts": row.parts})
        cursor = row.parts_seq

    while True:
        entries = await log.wait_after(message_id, cursor, SSE_WAIT)
        if entries:
            for entry in entries:
                yield _entry_frame(entry)
                cursor = entry.seq
                if entry.event == "done":
                    return
            continue
        row = await asyncio.to_thread(_read_row, message_id)
        if row is None or row.settled:
            # A last read closes the race with an append that landed after
            # the empty wait but before the row read.
            entries = await log.read_after(message_id, cursor)
            for entry in entries:
                yield _entry_frame(entry)
                if entry.event == "done":
                    return
            yield _frame(None, "done", {})
            return
        yield ": keepalive\n\n"
