"""Contract tests for the turn log, over the memory and Redis implementations."""

import asyncio
import os
import threading
import uuid
from collections.abc import AsyncIterator

import pytest
import redis.asyncio as aioredis

from pypsa_app.backend.schemas.turn_events import (
    DoneEvent,
    FailureEvent,
    TextDeltaEvent,
)
from pypsa_app.backend.services.agent import turn_log as turn_log_module
from pypsa_app.backend.services.agent.turn_log import (
    LOG_TTL,
    LogEntry,
    LogFrame,
    MemoryTurnLog,
    RedisTurnLog,
    TurnLog,
    frame_of,
)


def _turn_log_params() -> list:
    redis_mark = (
        pytest.mark.xdist_group("redis")
        if os.environ.get("TEST_REDIS_URL")
        else pytest.mark.skip(reason="TEST_REDIS_URL not set")
    )
    return [
        pytest.param("memory", id="memory"),
        pytest.param("redis", id="redis", marks=redis_mark),
    ]


@pytest.fixture(params=_turn_log_params())
async def turn_log(request: pytest.FixtureRequest) -> AsyncIterator[TurnLog]:
    """A turn log over the in-memory and Redis implementations.

    The Redis leg skips without `TEST_REDIS_URL`. Tests use fresh turn ids, so
    the shared database needs no flushing.
    """
    log: TurnLog
    if request.param == "redis":
        log = RedisTurnLog(os.environ["TEST_REDIS_URL"])
    else:
        log = MemoryTurnLog()
    yield log
    await log.aclose()


def _entries(*seqs: int) -> list[LogEntry]:
    return [LogEntry(seq=s, event=TextDeltaEvent(delta=str(s))) for s in seqs]


def _frames(*seqs: int) -> list[LogFrame]:
    return [frame_of(e) for e in _entries(*seqs)]


def test_a_frame_carries_the_event_name_and_json_with_the_event_key() -> None:
    frame = frame_of(LogEntry(4, FailureEvent(kind="timeout", message="slow")))

    assert frame == LogFrame(
        4,
        "failure",
        '{"event":"failure","kind":"timeout","message":"slow","status":null}',
    )


async def test_frames_round_trip_without_validation(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    await turn_log.append(
        turn,
        [
            LogEntry(1, TextDeltaEvent(delta="x")),
            LogEntry(2, DoneEvent(outcome="error")),
        ],
    )

    assert await turn_log.read_after(turn, 0) == [
        LogFrame(1, "text-delta", '{"event":"text-delta","delta":"x"}'),
        LogFrame(2, "done", '{"event":"done","outcome":"error"}'),
    ]


async def test_append_then_read_returns_entries_in_order(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    await turn_log.append(turn, _entries(1, 2, 3))
    assert await turn_log.read_after(turn, 0) == _frames(1, 2, 3)


async def test_reappend_is_a_noop(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    await turn_log.append(turn, _entries(1, 2, 3))
    await turn_log.append(turn, _entries(1, 2, 3))
    await turn_log.append(turn, _entries(2))
    await turn_log.append(turn, _entries(3, 4))
    assert await turn_log.read_after(turn, 0) == _frames(1, 2, 3, 4)


async def test_read_after_excludes_the_given_seq(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    await turn_log.append(turn, _entries(1, 2, 3))
    assert await turn_log.read_after(turn, 2) == _frames(3)
    assert await turn_log.read_after(turn, 3) == []


async def test_wait_after_returns_on_concurrent_append(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    waiter = asyncio.create_task(turn_log.wait_after(turn, 0, 10.0))
    await asyncio.sleep(0.2)
    assert not waiter.done()
    await turn_log.append(turn, _entries(1))
    assert await asyncio.wait_for(waiter, 5.0) == _frames(1)


async def test_wait_after_returns_at_once_when_entries_exist(
    turn_log: TurnLog,
) -> None:
    turn = uuid.uuid4()
    await turn_log.append(turn, _entries(1, 2))
    assert await turn_log.wait_after(turn, 1, 10.0) == _frames(2)


async def test_wait_after_times_out_empty(turn_log: TurnLog) -> None:
    turn = uuid.uuid4()
    assert await turn_log.wait_after(turn, 0, 0.2) == []


async def test_unknown_turn_reads_empty(turn_log: TurnLog) -> None:
    assert await turn_log.read_after(uuid.uuid4(), 0) == []


async def test_turns_are_isolated(turn_log: TurnLog) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await turn_log.append(a, _entries(1))
    await turn_log.append(b, _entries(1, 2))
    assert await turn_log.read_after(a, 0) == _frames(1)
    assert await turn_log.read_after(b, 0) == _frames(1, 2)


async def test_memory_log_prunes_turns_untouched_past_the_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(turn_log_module.time, "monotonic", lambda: clock[0])
    log = MemoryTurnLog()
    old, fresh = uuid.uuid4(), uuid.uuid4()
    await log.append(old, _entries(1))
    clock[0] += LOG_TTL + 1
    await log.append(fresh, _entries(1))

    assert await log.read_after(old, 0) == []
    assert await log.read_after(fresh, 0) == _frames(1)


@pytest.mark.skipif(
    not os.environ.get("TEST_REDIS_URL"), reason="TEST_REDIS_URL not set"
)
@pytest.mark.xdist_group("redis")
async def test_redis_key_carries_a_ttl() -> None:
    log = RedisTurnLog(os.environ["TEST_REDIS_URL"])
    client = aioredis.Redis.from_url(os.environ["TEST_REDIS_URL"])
    turn = uuid.uuid4()
    try:
        await log.append(turn, _entries(1))
        ttl = await client.ttl(f"turn-log:{turn}")
        assert 0 < ttl <= LOG_TTL
    finally:
        await client.aclose()
        await log.aclose()


async def test_memory_waiter_on_another_loop_is_woken() -> None:
    log = MemoryTurnLog()
    turn = uuid.uuid4()
    result: list[list[LogEntry]] = []
    started = threading.Event()

    def run() -> None:
        async def wait() -> None:
            task = asyncio.create_task(log.wait_after(turn, 0, 10.0))
            await asyncio.sleep(0.1)
            started.set()
            result.append(await task)

        asyncio.run(wait())

    thread = threading.Thread(target=run)
    thread.start()
    assert await asyncio.to_thread(started.wait, 5.0)
    await asyncio.sleep(0.1)
    await log.append(turn, _entries(1))
    await asyncio.to_thread(thread.join, 5.0)
    assert not thread.is_alive()
    assert result == [_frames(1)]
