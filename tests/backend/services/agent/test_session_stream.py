"""The session's SSE stream over the session log."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.session_events import (
    TextDeltaFrame,
)
from pypsa_app.backend.services.agent import session_stream
from pypsa_app.backend.services.agent.session_log import (
    ZERO_ID,
    MemorySessionLog,
    publish,
)
from pypsa_app.backend.services.agent.session_stream import session_sse
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

KEEPALIVE = ": keepalive\n\n"


@pytest.fixture(autouse=True)
def _fast_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_stream, "SSE_WAIT", 0.05)


def _row(
    db: Session, *, status: MessageStatus = MessageStatus.STREAMING
) -> AgentMessage:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    row = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": []},
        status=status,
    )
    db.add(row)
    db.commit()
    return row


def _delta(message_id: uuid.UUID, text: str) -> TextDeltaFrame:
    return TextDeltaFrame(message_id=message_id, delta=text)


async def _drain(stream: Any, limit: int = 20) -> list[str]:
    frames = []
    async for frame in stream:
        frames.append(frame)
        if len(frames) >= limit:
            break
    return frames


def _lines(frame: str) -> list[str]:
    return frame.splitlines()


def _data(frame: str) -> dict[str, Any]:
    line = next(x for x in frame.splitlines() if x.startswith("data: "))
    return json.loads(line.removeprefix("data: "))


async def test_the_session_stream_starts_after_the_head_and_replays_nothing_earlier(
    engine_db: Session,
) -> None:
    log = MemorySessionLog()
    row = _row(engine_db)
    await publish(log, row.session_id, [_delta(row.id, "old")])
    cursor = await log.head(row.session_id)
    task = asyncio.create_task(
        _drain(session_sse(log, row.session_id, cursor), limit=1)
    )

    [new_id] = await publish(log, row.session_id, [_delta(row.id, "new")])

    [frame] = await asyncio.wait_for(task, 5)
    assert _lines(frame)[:2] == [f"id: {new_id}", "event: text-delta"]
    assert _data(frame)["delta"] == "new"


async def test_the_session_stream_follows_appends_with_ids_in_order(
    engine_db: Session,
) -> None:
    log = MemorySessionLog()
    row = _row(engine_db)
    cursor = await log.head(row.session_id)
    task = asyncio.create_task(
        _drain(session_sse(log, row.session_id, cursor), limit=3)
    )

    ids = await publish(log, row.session_id, [_delta(row.id, "a"), _delta(row.id, "b")])
    ids += await publish(log, row.session_id, [_delta(row.id, "c")])

    frames = await asyncio.wait_for(task, 5)
    assert [_lines(f)[0] for f in frames] == [f"id: {i}" for i in ids]


async def test_an_idle_session_stream_yields_keepalives(engine_db: Session) -> None:
    frames = await _drain(
        session_sse(MemorySessionLog(), uuid.uuid4(), ZERO_ID), limit=2
    )

    assert frames == [KEEPALIVE, KEEPALIVE]
