"""Contract tests for the job nudge, over the memory and Redis implementations, and
the session listeners that publish a commit's enqueued kinds."""

import asyncio
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs, jobs_nudge
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs_nudge import (
    JobNudge,
    MemoryJobNudge,
    RedisJobNudge,
    build_job_nudge,
)
from pypsa_app.backend.models import Job
from pypsa_app.backend.settings import JOB_KINDS, JobKind
from pypsa_app.backend.settings import current as current_settings
from tests.support.settings import settings_override
from tests.support.waiting import async_wait_for


def _nudge_params() -> list:
    redis_mark = (
        pytest.mark.xdist_group("redis")
        if os.environ.get("TEST_REDIS_URL")
        else pytest.mark.skip(reason="TEST_REDIS_URL not set")
    )
    return [
        pytest.param("memory", id="memory"),
        pytest.param("redis", id="redis", marks=redis_mark),
    ]


@pytest.fixture(params=_nudge_params())
async def nudge(request: pytest.FixtureRequest) -> AsyncIterator[JobNudge]:
    """A nudge over the in-memory and Redis implementations, fresh per test.

    The Redis leg skips without `TEST_REDIS_URL`. Its first `wait` starts the
    subscription, so the fixture waits once before the test publishes; a publish
    before the subscription exists would reach nobody.
    """
    instance: JobNudge
    if request.param == "redis":
        instance = RedisJobNudge(os.environ["TEST_REDIS_URL"])
        await instance.wait(0.3, JOB_KINDS)
    else:
        instance = MemoryJobNudge()
    yield instance
    await instance.aclose()


async def _timed_wait(nudge: JobNudge, limit: float, kinds=JOB_KINDS) -> float:
    start = time.monotonic()
    await nudge.wait(limit, kinds)
    return time.monotonic() - start


def _memory(nudge: JobNudge) -> MemoryJobNudge:
    """The in-memory nudge a Redis one feeds from its listener."""
    return nudge if isinstance(nudge, MemoryJobNudge) else nudge._inner  # type: ignore[attr-defined]


async def _until_waiting(nudge: JobNudge) -> None:
    inner = _memory(nudge)
    await async_wait_for(
        lambda: True if inner._waiter is not None else None,
        timeout=5,
        interval=0.01,
        message="the waiter never started waiting",
    )


async def test_publish_wakes_a_concurrent_waiter(nudge: JobNudge) -> None:
    waiter = asyncio.create_task(_timed_wait(nudge, 10.0))
    await _until_waiting(nudge)

    nudge.publish("turn")

    assert await asyncio.wait_for(waiter, 5.0) < 2.0


async def _settings_waiting(nudge: JobNudge) -> None:
    inner = _memory(nudge)
    await async_wait_for(
        lambda: True if inner._settings_waiter is not None else None,
        timeout=5,
        interval=0.01,
        message="the settings waiter never started waiting",
    )


async def test_publish_settings_wakes_a_settings_waiter(nudge: JobNudge) -> None:
    waiter = asyncio.create_task(nudge.wait_settings(10.0))
    await _settings_waiting(nudge)

    nudge.publish_settings()

    assert await asyncio.wait_for(waiter, 5.0) is True


async def test_a_settings_wait_without_a_nudge_returns_false_at_its_timeout(
    nudge: JobNudge,
) -> None:
    assert await nudge.wait_settings(0.2) is False


async def test_a_job_wait_does_not_consume_a_settings_nudge(nudge: JobNudge) -> None:
    nudge.publish_settings()
    inner = _memory(nudge)
    await async_wait_for(  # Redis delivers asynchronously
        lambda: True if inner._settings_pending else None,
        timeout=5,
        interval=0.01,
        message="the settings nudge was never delivered",
    )

    await nudge.wait(0.1, JOB_KINDS)

    assert await nudge.wait_settings(1.0) is True


async def test_a_settings_nudge_does_not_wake_a_job_wait(nudge: JobNudge) -> None:
    nudge.publish_settings()

    assert await _timed_wait(nudge, 0.3) >= 0.29


async def test_a_nudge_between_two_waits_is_not_lost(nudge: JobNudge) -> None:
    await nudge.wait(0.05, JOB_KINDS)
    nudge.publish("run")
    inner = _memory(nudge)
    await async_wait_for(  # Redis delivers asynchronously
        lambda: True if inner._pending else None,
        timeout=5,
        interval=0.01,
        message="the nudge was never delivered",
    )

    assert await _timed_wait(nudge, 10.0) < 1.0


async def test_a_wait_without_a_nudge_returns_at_its_timeout(nudge: JobNudge) -> None:
    elapsed = await _timed_wait(nudge, 0.2)

    assert 0.19 <= elapsed < 1.0


async def test_a_kind_outside_the_served_set_is_dropped(nudge: JobNudge) -> None:
    nudge.publish("turn")

    assert await _timed_wait(nudge, 0.3, {"run"}) >= 0.29
    assert await _timed_wait(nudge, 0.3, {"turn"}) >= 0.29


async def test_publish_from_another_thread_wakes_the_memory_waiter() -> None:
    nudge = MemoryJobNudge()
    waiter = asyncio.create_task(_timed_wait(nudge, 10.0))
    await _until_waiting(nudge)

    await asyncio.to_thread(nudge.publish, "clone")

    assert await asyncio.wait_for(waiter, 5.0) < 1.0


async def test_an_unreachable_redis_logs_once_per_outage_and_falls_back_to_the_poll(
    caplog: pytest.LogCaptureFixture,
) -> None:
    nudge = RedisJobNudge("redis://127.0.0.1:1/0")
    caplog.set_level(logging.WARNING, logger=jobs_nudge.__name__)
    try:
        nudge.publish("run")
        nudge.publish("run")
        publish_warnings = [
            r for r in caplog.records if "Publishing a job nudge" in r.message
        ]
        assert len(publish_warnings) == 1

        for _ in range(3):
            elapsed = await _timed_wait(nudge, 0.2)
            assert 0.19 <= elapsed < 1.0
        listen_warnings = [
            r for r in caplog.records if "subscription lost" in r.message
        ]
        assert len(listen_warnings) == 1
    finally:
        await nudge.aclose()


async def test_each_channel_keeps_its_own_publish_failure_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    nudge = RedisJobNudge("redis://127.0.0.1:1/0")
    caplog.set_level(logging.INFO, logger=jobs_nudge.__name__)
    try:
        nudge.publish_settings()
        nudge.publish_settings()
        nudge.publish("run")
        warnings = [r.message for r in caplog.records if "failed" in r.message]
        assert len(warnings) == 2
        assert any("settings nudge" in m for m in warnings)
        assert any("job nudge" in m for m in warnings)
    finally:
        await nudge.aclose()


@pytest.mark.skipif(not os.environ.get("TEST_REDIS_URL"), reason="needs redis")
@pytest.mark.xdist_group("redis")
async def test_a_restored_subscription_logs_once_and_rearms_the_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    nudge = RedisJobNudge(os.environ["TEST_REDIS_URL"])
    nudge._listen_failing = True
    caplog.set_level(logging.INFO, logger=jobs_nudge.__name__)
    try:
        await nudge.wait(0.3, JOB_KINDS)

        assert [r.message for r in caplog.records] == [
            "Job nudge subscription restored"
        ]
        assert nudge._listen_failing is False
    finally:
        await nudge.aclose()


async def test_build_picks_redis_in_server_mode_and_memory_in_local() -> None:
    assert isinstance(build_job_nudge(current_settings()), MemoryJobNudge)
    server = build_job_nudge(
        settings_override(
            mode="server",
            database_url="postgresql+psycopg2://u:p@localhost:5432/db",
            redis_url="redis://localhost:6379/0",
        )
    )
    try:
        assert isinstance(server, RedisJobNudge)
    finally:
        await server.aclose()


def test_install_then_current_returns_the_installed_nudge() -> None:
    nudge = MemoryJobNudge()

    jobs_nudge.install(nudge)

    assert jobs_nudge.current() is nudge


class _RecordingNudge(MemoryJobNudge):
    """Records each published kind and whether its job row was visible then."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[str] = []
        self.visible: list[bool] = []

    def publish(self, kind: JobKind) -> None:
        self.published.append(kind)
        with new_session() as db:
            self.visible.append(
                db.scalar(select(Job.id).where(Job.kind == kind).limit(1)) is not None
            )
        super().publish(kind)


@pytest.fixture
def recorder() -> _RecordingNudge:
    nudge = _RecordingNudge()
    jobs_nudge.install(nudge)
    return nudge


def test_a_committed_enqueue_publishes_its_kind_once(
    engine_db: Session, recorder: _RecordingNudge
) -> None:
    jobs.enqueue(engine_db, "turn", uuid.uuid4(), group_key=None)
    assert recorder.published == []

    engine_db.commit()

    assert recorder.published == ["turn"]


def test_one_commit_publishes_each_kind_once(
    engine_db: Session, recorder: _RecordingNudge
) -> None:
    jobs.enqueue(engine_db, "run", uuid.uuid4(), group_key=None)
    jobs.enqueue(engine_db, "run", uuid.uuid4(), group_key=None)
    jobs.enqueue(engine_db, "task", uuid.uuid4(), group_key=None)

    engine_db.commit()

    assert recorder.published == ["run", "task"]


def test_a_rolled_back_enqueue_publishes_nothing(
    engine_db: Session, recorder: _RecordingNudge
) -> None:
    jobs.enqueue(engine_db, "run", uuid.uuid4(), group_key=None)
    engine_db.rollback()
    engine_db.commit()

    assert recorder.published == []


def test_the_publish_happens_after_the_commit(
    engine_db: Session, recorder: _RecordingNudge
) -> None:
    jobs.enqueue(engine_db, "turn", uuid.uuid4(), group_key=None)

    engine_db.commit()

    assert recorder.visible == [True]
