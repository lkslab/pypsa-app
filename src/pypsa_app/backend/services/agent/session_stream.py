"""The viewer's SSE stream, read from the session log."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator

    from pypsa_app.backend.services.agent.session_log import LogFrame, SessionLog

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
