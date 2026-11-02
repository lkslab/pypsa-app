"""Session frames published from a fresh read, for writers outside the sink.

Every caller publishes after the commit that made the frame true, so each
helper reads the rows in its own session and says nothing for a gone one.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.monitors import monitors_frame
from pypsa_app.backend.services.agent.session_log import publish
from pypsa_app.backend.services.agent.session_view import message_frame, session_frame

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.session_events import (
        MessageFrame,
        MonitorsFrame,
        SessionFrame,
        WireFrame,
    )
    from pypsa_app.backend.services.agent.session_log import SessionLog


def _read_message(message_id: uuid.UUID) -> tuple[uuid.UUID, MessageFrame] | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None:
            return None
        return row.session_id, message_frame(row)


def _read_session(session_id: uuid.UUID) -> SessionFrame | None:
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        return None if session is None else session_frame(session)


def _read_monitors(session_id: uuid.UUID) -> MonitorsFrame:
    with new_session() as db:
        return monitors_frame(db, session_id)


def _read_turn_opened(
    reply_id: uuid.UUID, *, skill_loaded: bool
) -> tuple[uuid.UUID, list[WireFrame]] | None:
    with new_session() as db:
        reply = db.get(AgentMessage, reply_id)
        if reply is None:
            return None
        frames: list[WireFrame] = []
        prompt = (
            db.get(AgentMessage, reply.prompt_id)
            if reply.prompt_id is not None
            else None
        )
        if prompt is not None:
            frames.append(message_frame(prompt))
        frames.append(message_frame(reply))
        if skill_loaded:
            frames.append(session_frame(reply.session))
        return reply.session_id, frames


async def announce_messages(log: SessionLog, message_ids: Sequence[uuid.UUID]) -> None:
    """Publish each row's ``message`` frame to its own session, in the given order."""
    for message_id in message_ids:
        read = await asyncio.to_thread(_read_message, message_id)
        if read is None:
            continue
        session_id, frame = read
        await publish(log, session_id, [frame])


async def announce_session(log: SessionLog, session_id: uuid.UUID) -> None:
    """Publish the session's own fields as they stand now."""
    frame = await asyncio.to_thread(_read_session, session_id)
    if frame is not None:
        await publish(log, session_id, [frame])


async def announce_monitors(log: SessionLog, session_id: uuid.UUID) -> None:
    """Publish the session's full monitor list as it stands now."""
    frame = await asyncio.to_thread(_read_monitors, session_id)
    await publish(log, session_id, [frame])


async def announce_turn_opened(
    log: SessionLog, reply_id: uuid.UUID, *, skill_loaded: bool
) -> None:
    """Publish a claimed turn: its prompt row, the reply row, then the session
    when the claim loaded a skill."""
    read = await asyncio.to_thread(
        _read_turn_opened, reply_id, skill_loaded=skill_loaded
    )
    if read is None:
        return
    session_id, frames = read
    await publish(log, session_id, frames)
