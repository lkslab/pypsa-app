"""The worker loop's in-loop kinds: caps, cancel flags, lost leases and stop grace."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session

if TYPE_CHECKING:
    import pytest

from tests.support.waiting import async_wait_for
from tests.worker.loop.helpers import (
    ALL_CAPS,
    ALL_KINDS,
    TIMING,
    FakeRunner,
    FakeSpawner,
    _enqueue,
    _inloop_worker,
    _job,
    _passes,
    _running,
    _worker,
)

# -- in-loop kinds ---------------------------------------------------------


async def test_an_in_loop_kind_is_claimed_up_to_its_cap_and_never_above(
    engine_db,
) -> None:
    for _ in range(3):
        _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner, caps={**ALL_CAPS, "turn": 2})

    async with _running(worker):
        await async_wait_for(
            lambda: len(runner.calls) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="two turns claimed",
        )
        await _passes(worker, 6)
        assert len(runner.calls) == 2
        assert worker.held["turn"] == 2
        runner.release.set()
        await async_wait_for(
            lambda: len(runner.calls) == 3 or None,
            timeout=5.0,
            interval=0.02,
            message="the third turn after a free slot",
        )


async def test_a_worker_without_a_runner_never_claims_the_kind(engine_db) -> None:
    ref = _enqueue("turn")
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=ALL_KINDS, caps=ALL_CAPS)
    assert worker.kinds == {
        "run",
        "clone",
        "settle",
        "reconcile",
        "fill",
        "publish",
        "proposal",
    }

    async with _running(worker):
        await _passes(worker, 6)

    assert spawner.children == []
    assert _job(ref, "turn").claimed_by is None


async def test_the_cancel_flag_reaches_the_runner_within_one_heartbeat(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner)

    async with _running(worker):
        await async_wait_for(
            lambda: len(runner.calls) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        signals = runner.calls[0][1]
        assert not signals.cancel.is_set()
        with new_session() as db:
            jobs.request_cancel(db, "turn", ref)
            db.commit()
        await async_wait_for(
            lambda: signals.cancel.is_set() or None,
            timeout=5.0,
            interval=0.02,
            message="the cancel flag is set",
        )
        assert not signals.stop.is_set()
        runner.release.set()


async def test_a_lost_lease_cancels_the_runner_task(engine_db) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner(ignore_stop=True)
    worker = _inloop_worker(runner)

    async with _running(worker):
        await async_wait_for(
            lambda: len(runner.calls) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        with new_session() as db:
            job = jobs.open_job(db, "turn", ref)
            assert job is not None
            job.claimed_by = uuid.uuid4()
            db.commit()
        await async_wait_for(
            lambda: runner.cancelled == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="the runner is cancelled",
        )
        await async_wait_for(
            lambda: worker.held["turn"] == 0 or None,
            timeout=5.0,
            interval=0.02,
            message="the handle is dropped",
        )

    assert _job(ref, "turn").claimed_by is not None


async def test_a_runner_that_raises_leaves_its_job_open_and_claiming_goes_on(
    engine_db, caplog: pytest.LogCaptureFixture
) -> None:
    first = _enqueue("turn")
    runner = FakeRunner(raises=True)
    worker = _inloop_worker(runner, caps={**ALL_CAPS, "turn": 1})

    async with _running(worker):
        await async_wait_for(
            lambda: len(runner.calls) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        await async_wait_for(
            lambda: worker.held["turn"] == 0 or None,
            timeout=5.0,
            interval=0.02,
            message="the handle is dropped",
        )
        job = _job(first, "turn")
        assert job.done_at is None
        assert job.claimed_by is not None
        second = _enqueue("turn")
        await async_wait_for(
            lambda: len(runner.calls) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the next turn is claimed",
        )

    assert {c[0].ref_id for c in runner.calls} == {first, second}
    assert any(str(_job(first, "turn").id) in str(r.__dict__) for r in caplog.records)


async def test_stop_signals_first_and_awaits_a_runner_inside_the_grace(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner)
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(runner.calls) == 1 or None,
        timeout=5.0,
        interval=0.02,
        message="claimed",
    )
    signals = runner.calls[0][1]

    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)

    assert signals.stop.is_set()
    assert runner.cancelled == 0
    assert _job(ref, "turn").done_at is not None


async def test_stop_cancels_a_runner_after_the_grace_while_a_child_is_terminated(
    engine_db,
) -> None:
    _enqueue("turn")
    _enqueue("run")
    runner = FakeRunner(ignore_stop=True)
    spawner = FakeSpawner(exit_on_terminate=False)
    worker = _inloop_worker(
        runner,
        spawner,
        caps={**ALL_CAPS, "turn": 1, "run": 1},
        timing=replace(TIMING, turn_stop_grace=0.3),
    )
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: (len(runner.calls) == 1 and len(spawner.children) == 1) or None,
        timeout=5.0,
        interval=0.02,
        message="both",
    )
    signals = runner.calls[0][1]

    started = time.monotonic()
    worker.request_stop()
    await async_wait_for(
        lambda: spawner.children[0].terminated or None,
        timeout=5.0,
        interval=0.02,
        message="the child is terminated",
    )
    assert time.monotonic() - started < 0.3
    assert signals.stop.is_set()
    assert runner.cancelled == 0
    spawner.children[0].finish(-15)
    await asyncio.wait_for(task, timeout=5)

    assert runner.cancelled == 1
    assert time.monotonic() - started >= 0.3
    assert worker.held == {"run": 0, "task": 0, "turn": 0}


async def test_a_cancel_during_the_drain_grace_reaches_the_runner(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner(ignore_stop=True)
    worker = _inloop_worker(runner, timing=replace(TIMING, turn_stop_grace=5.0))
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(runner.calls) == 1 or None,
        timeout=5.0,
        interval=0.02,
        message="claimed",
    )
    signals = runner.calls[0][1]

    worker.request_stop()
    await async_wait_for(
        lambda: signals.stop.is_set() or None,
        timeout=5.0,
        interval=0.02,
        message="the drain started",
    )
    with new_session() as db:
        jobs.request_cancel(db, "turn", ref)
        db.commit()
    await async_wait_for(
        lambda: signals.cancel.is_set() or None,
        timeout=5.0,
        interval=0.02,
        message="the cancel reached the draining runner",
    )
    runner.release.set()
    await asyncio.wait_for(task, timeout=5)
