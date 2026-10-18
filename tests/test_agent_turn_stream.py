"""The viewer's SSE stream over the turn log."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.services.agent import turn_stream
from pypsa_app.backend.services.agent.turn_log import LogEntry, MemoryTurnLog
from pypsa_app.backend.services.agent.turn_stream import turn_sse
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    import uuid

    import pytest
    from sqlalchemy.orm import Session


def _row(
    db: Session,
    *,
    status: MessageStatus = MessageStatus.STREAMING,
    parts: list[dict[str, Any]] | None = None,
    parts_seq: int = 0,
) -> uuid.UUID:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    row = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": parts or []},
        status=status,
        parts_seq=parts_seq,
    )
    db.add(row)
    db.commit()
    return row.id


def _entries(*items: tuple[int, str, dict[str, Any]]) -> list[LogEntry]:
    return [LogEntry(s, e, d) for s, e, d in items]


async def _drain(stream: Any, limit: int = 20) -> list[str]:
    frames = []
    async for frame in stream:
        frames.append(frame)
        if len(frames) >= limit:
            break
    return frames


def _ids(frames: list[str]) -> list[str]:
    return [f.splitlines()[0] for f in frames]


async def test_a_fresh_join_yields_the_snapshot_then_the_tail_after_parts_seq(
    engine_db: Session,
) -> None:
    log = MemoryTurnLog()
    parts = [{"type": "text", "text": "hi"}]
    message_id = _row(engine_db, parts=parts, parts_seq=2)
    await log.append(
        message_id,
        _entries(
            (1, "text-delta", {"delta": "h"}),
            (2, "tool-call", {"id": "c"}),
            (3, "text-delta", {"delta": "x"}),
            (4, "done", {}),
        ),
    )

    frames = await _drain(turn_sse(log, message_id, None))

    assert _ids(frames) == ["id: 2", "id: 3", "id: 4"]
    assert frames[0].splitlines()[1] == "event: snapshot"
    assert json.loads(frames[0].splitlines()[2].removeprefix("data: ")) == {
        "parts": parts
    }
    assert frames[1].splitlines()[1] == "event: text-delta"
    assert frames[2].splitlines()[1] == "event: done"


async def test_a_queued_row_is_live_so_a_join_gets_the_snapshot_and_the_tail(
    engine_db: Session,
) -> None:
    log = MemoryTurnLog()
    message_id = _row(engine_db, status=MessageStatus.QUEUED)
    await log.append(
        message_id, _entries((1, "text-delta", {"delta": "h"}), (2, "done", {}))
    )

    frames = await _drain(turn_sse(log, message_id, None))

    assert _ids(frames) == ["id: 0", "id: 1", "id: 2"]
    assert frames[0].splitlines()[1] == "event: snapshot"


async def test_last_event_id_resumes_after_it_with_no_duplicate(
    engine_db: Session,
) -> None:
    log = MemoryTurnLog()
    message_id = _row(engine_db)
    await log.append(
        message_id,
        _entries(
            (1, "text-delta", {"delta": "a"}),
            (2, "text-delta", {"delta": "b"}),
            (3, "done", {}),
        ),
    )

    frames = await _drain(turn_sse(log, message_id, 1))

    assert _ids(frames) == ["id: 2", "id: 3"]


async def test_a_live_tail_follows_appends_until_done(engine_db: Session) -> None:
    log = MemoryTurnLog()
    message_id = _row(engine_db)
    task = asyncio.create_task(_drain(turn_sse(log, message_id, 0)))
    await asyncio.sleep(0.05)

    await log.append(message_id, _entries((1, "text-delta", {"delta": "a"})))
    await log.append(message_id, _entries((2, "done", {})))

    assert _ids(await asyncio.wait_for(task, 5)) == ["id: 1", "id: 2"]


async def test_a_settled_row_with_no_cursor_yields_a_bare_done(
    engine_db: Session,
) -> None:
    message_id = _row(engine_db, status=MessageStatus.COMPLETE)

    frames = await _drain(turn_sse(MemoryTurnLog(), message_id, None))

    assert frames == ["event: done\ndata: {}\n\n"]


async def test_a_settled_row_with_a_lost_log_yields_a_synthetic_done(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_stream, "SSE_WAIT", 0.05)
    message_id = _row(engine_db, status=MessageStatus.INTERRUPTED)

    frames = await _drain(turn_sse(MemoryTurnLog(), message_id, 3))

    assert frames == ["event: done\ndata: {}\n\n"]


async def test_an_idle_streaming_row_yields_keepalives(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_stream, "SSE_WAIT", 0.05)
    message_id = _row(engine_db)

    frames = await _drain(turn_sse(MemoryTurnLog(), message_id, 0), limit=2)

    assert frames == [": keepalive\n\n", ": keepalive\n\n"]
