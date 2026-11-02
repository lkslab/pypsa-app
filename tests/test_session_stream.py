"""The session's SSE streams over the session log, and the per-message filter."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.session_events import (
    MessageFrame,
    PartFrame,
    TextDeltaFrame,
)
from pypsa_app.backend.services.agent import session_stream
from pypsa_app.backend.services.agent.session_log import (
    ZERO_ID,
    MemorySessionLog,
    publish,
)
from pypsa_app.backend.services.agent.session_stream import message_sse, session_sse
from pypsa_app.backend.services.agent.session_view import message_frame
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user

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


def _settled(row: AgentMessage, status: MessageStatus) -> MessageFrame:
    row.status = status
    return message_frame(row)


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


async def test_the_message_filter_replays_only_its_frames_and_ends_on_the_settled_one(
    engine_db: Session,
) -> None:
    log = MemorySessionLog()
    mine = _row(engine_db)
    other = AgentMessage(
        session_id=mine.session_id,
        role="assistant",
        parts={"version": 1, "parts": []},
        status=MessageStatus.COMPLETE,
        active=False,
    )
    engine_db.add(other)
    engine_db.commit()
    await publish(
        log,
        mine.session_id,
        [
            message_frame(mine),
            _delta(other.id, "theirs"),
            _delta(mine.id, "a"),
            message_frame(other),
            _settled(mine, MessageStatus.COMPLETE),
            _delta(mine.id, "after"),
        ],
    )

    frames = await _drain(message_sse(log, mine.session_id, mine.id))

    events = [_lines(f)[1] for f in frames]
    assert events == ["event: message", "event: text-delta", "event: message"]
    assert _data(frames[1])["delta"] == "a"
    assert _data(frames[-1])["message"]["status"] == "complete"
    assert all(_lines(f)[0].startswith("id: ") for f in frames)


async def test_the_message_filter_matches_a_part_frame_by_its_message_id(
    engine_db: Session,
) -> None:
    log = MemorySessionLog()
    row = _row(engine_db)
    part = {"type": "text", "text": "x"}
    await publish(
        log,
        row.session_id,
        [
            PartFrame.model_validate({"message_id": row.id, "index": 0, "part": part}),
            _settled(row, MessageStatus.CANCELLED),
        ],
    )

    frames = await _drain(message_sse(log, row.session_id, row.id))

    assert [_lines(f)[1] for f in frames] == ["event: part", "event: message"]


@pytest.mark.parametrize(
    "status",
    [
        MessageStatus.COMPLETE,
        MessageStatus.ERROR,
        MessageStatus.CANCELLED,
        MessageStatus.INTERRUPTED,
    ],
    ids=lambda s: s.value,
)
async def test_a_settled_row_with_an_empty_log_yields_a_synthesised_settled_frame(
    engine_db: Session, status: MessageStatus
) -> None:
    row = _row(engine_db, status=status)

    frames = await _drain(message_sse(MemorySessionLog(), row.session_id, row.id))

    [frame] = frames
    assert _lines(frame)[0] == "event: message"
    assert _data(frame)["message"]["id"] == str(row.id)
    assert _data(frame)["message"]["status"] == status.value


async def test_a_row_gone_from_the_database_ends_the_message_filter(
    engine_db: Session,
) -> None:
    row = _row(engine_db)
    session_id = row.session_id
    engine_db.delete(row)
    engine_db.commit()

    frames = await _drain(message_sse(MemorySessionLog(), session_id, row.id))

    assert frames == []


async def test_an_idle_streaming_row_keeps_the_message_filter_alive_with_keepalives(
    engine_db: Session,
) -> None:
    row = _row(engine_db)

    frames = await _drain(
        message_sse(MemorySessionLog(), row.session_id, row.id), limit=2
    )

    assert frames == [KEEPALIVE, KEEPALIVE]
