"""Contract tests for the session log, over the memory and Redis implementations."""

import asyncio
import os
import threading
import uuid
from collections.abc import AsyncIterator

import pytest
import redis.asyncio as aioredis

from pypsa_app.backend.schemas.session_events import TextDeltaFrame
from pypsa_app.backend.services.agent import session_log as session_log_module
from pypsa_app.backend.services.agent.session_log import (
    LOG_TTL,
    ZERO_ID,
    LogFrame,
    MemorySessionLog,
    RedisSessionLog,
    SessionLog,
    log_order,
    publish,
)
from tests.support.waiting import async_wait_for


def _session_log_params() -> list:
    redis_mark = (
        pytest.mark.xdist_group("redis")
        if os.environ.get("TEST_REDIS_URL")
        else pytest.mark.skip(reason="TEST_REDIS_URL not set")
    )
    return [
        pytest.param("memory", id="memory"),
        pytest.param("redis", id="redis", marks=redis_mark),
    ]


@pytest.fixture(params=_session_log_params())
async def session_log(request: pytest.FixtureRequest) -> AsyncIterator[SessionLog]:
    """A session log over the in-memory and Redis implementations.

    The Redis leg skips without `TEST_REDIS_URL`. Tests use fresh session ids,
    so the shared database needs no flushing.
    """
    log: SessionLog
    if request.param == "redis":
        log = RedisSessionLog(os.environ["TEST_REDIS_URL"])
    else:
        log = MemorySessionLog()
    yield log
    await log.aclose()


def _raw(*deltas: str) -> list[tuple[str, str]]:
    return [("text-delta", f'{{"delta":"{d}"}}') for d in deltas]


def _frames(ids: list[str], *deltas: str) -> list[LogFrame]:
    return [LogFrame(i, e, d) for i, (e, d) in zip(ids, _raw(*deltas), strict=True)]


@pytest.mark.parametrize(
    ("lower", "higher"),
    [
        pytest.param("1-0", "2-0", id="first-half"),
        pytest.param("1-0", "1-1", id="second-half"),
        pytest.param("9-5", "10-0", id="numeric-not-lexical"),
    ],
)
def test_log_order_sorts_ids_numerically(lower: str, higher: str) -> None:
    assert log_order(lower) < log_order(higher)


async def test_append_assigns_ascending_ids_in_append_order(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    first = await session_log.append(session, _raw("a", "b"))
    second = await session_log.append(session, _raw("c"))

    ids = first + second
    assert len(ids) == 3
    assert [log_order(i) for i in ids] == sorted(log_order(i) for i in ids)
    assert len(set(ids)) == 3
    assert await session_log.read_after(session, ZERO_ID) == _frames(ids, "a", "b", "c")


async def test_head_is_zero_on_an_unknown_session_and_the_last_id_after_appends(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    assert await session_log.head(session) == ZERO_ID
    ids = await session_log.append(session, _raw("a", "b"))
    assert await session_log.head(session) == ids[-1]


async def test_read_after_zero_returns_everything_and_after_an_id_excludes_it(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    ids = await session_log.append(session, _raw("a", "b", "c"))

    assert await session_log.read_after(session, ZERO_ID) == _frames(ids, "a", "b", "c")
    assert await session_log.read_after(session, ids[1]) == _frames(ids[2:], "c")
    assert await session_log.read_after(session, ids[2]) == []


async def test_reappending_the_same_frame_stores_it_again(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    ids = await session_log.append(session, _raw("a"))
    ids += await session_log.append(session, _raw("a"))
    assert await session_log.read_after(session, ZERO_ID) == _frames(ids, "a", "a")


async def test_append_of_nothing_returns_no_ids_and_leaves_no_trace(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    assert await session_log.append(session, []) == []
    assert await session_log.head(session) == ZERO_ID


async def _parked(session_log: SessionLog, session: uuid.UUID) -> None:
    """Wait until a reader is blocked: a registered waiter on the memory log, a
    client blocked in `XREAD BLOCK` on the Redis server."""
    if isinstance(session_log, MemorySessionLog):

        def parked() -> bool | None:
            return True if session_log._waiters.get(session) else None

        await async_wait_for(
            parked, timeout=5, interval=0.005, message="the waiter never registered"
        )
        return
    probe = aioredis.Redis.from_url(os.environ["TEST_REDIS_URL"])

    async def blocked() -> bool | None:
        info = await probe.info("clients")
        return True if info["blocked_clients"] >= 1 else None

    try:
        await async_wait_for(
            blocked, timeout=5, interval=0.005, message="no client blocked on XREAD"
        )
    finally:
        await probe.aclose()


async def test_wait_after_returns_on_concurrent_append(session_log: SessionLog) -> None:
    session = uuid.uuid4()
    waiter = asyncio.create_task(session_log.wait_after(session, ZERO_ID, 10.0))
    await _parked(session_log, session)
    assert not waiter.done()
    ids = await session_log.append(session, _raw("a"))
    assert await asyncio.wait_for(waiter, 5.0) == _frames(ids, "a")


async def test_wait_after_returns_at_once_when_frames_exist(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    ids = await session_log.append(session, _raw("a", "b"))
    assert await session_log.wait_after(session, ids[0], 10.0) == _frames(ids[1:], "b")


async def test_wait_after_times_out_empty(session_log: SessionLog) -> None:
    assert await session_log.wait_after(uuid.uuid4(), ZERO_ID, 0.2) == []


async def test_unknown_session_reads_empty(session_log: SessionLog) -> None:
    assert await session_log.read_after(uuid.uuid4(), ZERO_ID) == []


async def test_sessions_are_isolated(session_log: SessionLog) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    a_ids = await session_log.append(a, _raw("a"))
    b_ids = await session_log.append(b, _raw("b", "c"))
    assert await session_log.read_after(a, ZERO_ID) == _frames(a_ids, "a")
    assert await session_log.read_after(b, ZERO_ID) == _frames(b_ids, "b", "c")
    assert await session_log.head(a) == a_ids[-1]


async def test_publish_serialises_frames_and_returns_the_assigned_ids(
    session_log: SessionLog,
) -> None:
    session = uuid.uuid4()
    message_id = uuid.UUID(int=7)
    ids = await publish(
        session_log, session, [TextDeltaFrame(message_id=message_id, delta="x")]
    )

    assert await session_log.head(session) == ids[0]
    assert await session_log.read_after(session, ZERO_ID) == [
        LogFrame(
            ids[0],
            "text-delta",
            f'{{"event":"text-delta","message_id":"{message_id}","delta":"x"}}',
        )
    ]


async def test_publish_of_nothing_touches_nothing(session_log: SessionLog) -> None:
    session = uuid.uuid4()
    assert await publish(session_log, session, []) == []
    assert await session_log.head(session) == ZERO_ID


async def test_memory_log_prunes_sessions_untouched_past_the_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(session_log_module.time, "monotonic", lambda: clock[0])
    log = MemorySessionLog()
    old, refreshed, fresh = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await log.append(old, _raw("a"))
    await log.append(refreshed, _raw("a"))
    clock[0] += LOG_TTL - 1
    kept = await log.append(refreshed, _raw("b"))
    clock[0] += 2
    fresh_ids = await log.append(fresh, _raw("a"))

    assert await log.read_after(old, ZERO_ID) == []
    assert await log.head(old) == ZERO_ID
    assert await log.head(refreshed) == kept[-1]
    assert await log.read_after(fresh, ZERO_ID) == _frames(fresh_ids, "a")


async def test_memory_ids_keep_ascending_across_ttl_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(session_log_module.time, "monotonic", lambda: clock[0])
    log = MemorySessionLog()
    session = uuid.uuid4()
    old = await log.append(session, _raw("a", "b", "c"))
    clock[0] += LOG_TTL + 1
    new = await log.append(session, _raw("d"))

    assert log_order(new[0]) > log_order(old[-1])


async def test_memory_ids_count_from_one_per_session() -> None:
    log = MemorySessionLog()
    a, b = uuid.uuid4(), uuid.uuid4()
    assert await log.append(a, _raw("a", "b")) == ["1-0", "2-0"]
    assert await log.append(a, _raw("c")) == ["3-0"]
    assert await log.append(b, _raw("a")) == ["1-0"]


@pytest.mark.skipif(
    not os.environ.get("TEST_REDIS_URL"), reason="TEST_REDIS_URL not set"
)
@pytest.mark.xdist_group("redis")
async def test_redis_key_carries_a_ttl_and_publish_ids_match_head() -> None:
    log = RedisSessionLog(os.environ["TEST_REDIS_URL"])
    client = aioredis.Redis.from_url(os.environ["TEST_REDIS_URL"])
    session = uuid.uuid4()
    try:
        ids = await publish(
            log, session, [TextDeltaFrame(message_id=uuid.UUID(int=1), delta="x")]
        )
        ttl = await client.ttl(f"session-log:{session}")
        assert 0 < ttl <= LOG_TTL
        assert await log.head(session) == ids[0]
    finally:
        await client.aclose()
        await log.aclose()


async def test_memory_waiter_on_another_loop_is_woken() -> None:
    log = MemorySessionLog()
    session = uuid.uuid4()
    result: list[list[LogFrame]] = []
    started = threading.Event()

    def run() -> None:
        async def wait() -> None:
            task = asyncio.create_task(log.wait_after(session, ZERO_ID, 10.0))
            await async_wait_for(
                lambda: True if log._waiters.get(session) else None,
                timeout=5,
                interval=0.005,
                message="the waiter never registered",
            )
            started.set()
            result.append(await task)

        asyncio.run(wait())

    thread = threading.Thread(target=run)
    thread.start()
    assert await asyncio.to_thread(started.wait, 5.0)
    ids = await log.append(session, _raw("a"))
    await asyncio.to_thread(thread.join, 5.0)
    assert not thread.is_alive()
    assert result == [_frames(ids, "a")]
