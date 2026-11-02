"""The viewer's SSE streams, read from the session log."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import OPEN_STATUSES, AgentMessage
from pypsa_app.backend.services.agent.session_log import ZERO_ID, LogFrame
from pypsa_app.backend.services.agent.session_view import message_frame

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator

    from pypsa_app.backend.services.agent.session_log import SessionLog

SSE_WAIT = 15.0
"""Seconds one log wait blocks before the stream sends a keepalive."""

KEEPALIVE = ": keepalive\n\n"


def sse(frame: LogFrame) -> str:
    """One log frame as an SSE message."""
    return f"id: {frame.id}\nevent: {frame.event}\ndata: {frame.data}\n\n"


async def open_session_stream(
    log: SessionLog, session_id: uuid.UUID
) -> AsyncIterator[str]:
    """The session stream from the log head as of now.

    The cursor is fixed when this is awaited, so await it before the headers go out.
    """
    cursor = await log.head(session_id)
    return session_sse(log, session_id, cursor)


async def session_sse(
    log: SessionLog, session_id: uuid.UUID, cursor: str
) -> AsyncIterator[str]:
    """Yield every frame appended after ``cursor``, forever."""
    while True:
        frames = await log.wait_after(session_id, cursor, SSE_WAIT)
        if not frames:
            yield KEEPALIVE
            continue
        for frame in frames:
            yield sse(frame)
            cursor = frame.id


def _about(frame: LogFrame, message_id: str) -> bool:
    """Whether the frame names the message, by ``message_id`` or ``message.id``."""
    data = json.loads(frame.data)
    if data.get("message_id") == message_id:
        return True
    message = data.get("message")
    return isinstance(message, dict) and message.get("id") == message_id


def _settles(frame: LogFrame) -> bool:
    """Whether the frame is a ``message`` frame of a settled row."""
    if frame.event != "message":
        return False
    return json.loads(frame.data)["message"]["status"] not in OPEN_STATUSES


_RowState = Literal["gone", "open"]


def _read_row(message_id: uuid.UUID) -> LogFrame | _RowState:
    """The row's ``message`` frame once it is settled, else ``"gone"`` for a
    deleted row or ``"open"`` for one still running."""
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None:
            return "gone"
        if row.status in OPEN_STATUSES:
            return "open"
        frame = message_frame(row)
        return LogFrame(ZERO_ID, frame.event, frame.model_dump_json())


async def message_sse(
    log: SessionLog, session_id: uuid.UUID, message_id: uuid.UUID
) -> AsyncIterator[str]:
    """Yield the message's own frames from the log start, ending on its settled one."""
    wanted = str(message_id)
    cursor = ZERO_ID
    while True:
        frames = await log.wait_after(session_id, cursor, SSE_WAIT)
        for frame in frames:
            cursor = frame.id
            if not _about(frame, wanted):
                continue
            yield sse(frame)
            if _settles(frame):
                return
        if frames:
            continue
        row = await asyncio.to_thread(_read_row, message_id)
        if row == "gone":
            return
        if isinstance(row, LogFrame):
            # The log lost the settled frame, or it landed after the empty wait.
            for frame in await log.read_after(session_id, cursor):
                if _about(frame, wanted):
                    yield sse(frame)
                    if _settles(frame):
                        return
            yield f"event: {row.event}\ndata: {row.data}\n\n"
            return
        yield KEEPALIVE
