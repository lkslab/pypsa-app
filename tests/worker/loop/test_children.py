"""The worker loop's child processes: nudges, caps, leases, stop and the spawner."""

from __future__ import annotations

import asyncio
import itertools
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from pypsa_app.backend import jobs
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Job,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.worker import loop
from pypsa_app.worker.loop import Worker
from tests.support.timing import FakeClock, fast_timing
from tests.support.waiting import async_wait_for
from tests.worker.jobs.run.helpers import _backend, _queued_run
from tests.worker.loop.helpers import (
    INTERVAL,
    TIMING,
    FakeChild,
    FakeSpawner,
    _BrokenNudge,
    _count_claims,
    _enqueue,
    _job,
    _lease_expired,
    _mark_done,
    _nudge_seen,
    _nudge_waiter,
    _parked,
    _passes,
    _reap_only,
    _running,
    _worker,
)


async def test_an_enqueue_wakes_the_worker_before_the_poll(engine_db) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, claim_interval=60.0)

    async with _running(worker):
        await _parked(worker)
        await asyncio.to_thread(_enqueue, "run")
        committed = time.monotonic()
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the run is claimed",
        )
        assert time.monotonic() - committed < 0.1


async def test_a_nudge_for_an_unserved_kind_runs_no_claim_query(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _worker(
        FakeSpawner(), kinds=frozenset({"run"}), caps={"run": 2}, claim_interval=60.0
    )

    async with _running(worker):
        await _parked(worker)
        calls = _count_claims(monkeypatch)
        before = await _nudge_waiter()
        await asyncio.to_thread(_enqueue, "turn")
        await _nudge_seen(before)
        assert calls == []


async def test_a_nudge_for_a_full_kind_runs_no_claim_query(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"run"}), caps={"run": 1})
    _enqueue("run")

    async with _running(worker):
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the first run is claimed",
        )
        worker._claim_interval = 60.0
        await _passes(worker, 1)
        calls = _count_claims(monkeypatch)
        before = await _nudge_waiter()
        await asyncio.to_thread(_enqueue, "run")
        await _nudge_seen(before)
        assert calls == []


async def test_request_stop_ends_a_long_claim_wait(engine_db) -> None:
    worker = _worker(FakeSpawner(), claim_interval=60.0)
    task = asyncio.create_task(worker.run())
    await _parked(worker)

    worker.request_stop()

    await asyncio.wait_for(task, timeout=1.0)


async def test_a_raising_nudge_ends_the_loop_and_still_stops_the_children(
    engine_db,
) -> None:
    _enqueue("run")
    spawner = FakeSpawner()
    worker = Worker(
        kinds=frozenset({"run"}),
        caps={"run": 1},
        tick_interval=1000.0,
        reconcile=False,
        log=MemorySessionLog(),
        spawner=spawner,
        nudge=_BrokenNudge(),
        timing=TIMING,
    )

    with pytest.raises(RuntimeError, match="nudge broke"):
        await asyncio.wait_for(worker.run(), timeout=10)

    assert [c.terminated for c in spawner.children] == [True]


async def test_claims_only_listed_kinds_and_never_above_a_cap(engine_db) -> None:
    runs = [_enqueue("run") for _ in range(3)]
    task_ref = _enqueue("clone")
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"run"}), caps={"run": 2, "task": 5})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="two runs claimed",
        )
        await _passes(worker, 6)
        assert len(spawner.children) == 2
        assert worker.held == {"run": 2}
        assert {c.ref_id for c in spawner.children} == set(runs[:2])
        assert _job(runs[2]).claimed_by is None
        assert _job(task_ref, "clone").claimed_by is None

        first = spawner.children[0]
        _mark_done("run", first.ref_id)
        first.finish(0)
        await async_wait_for(
            lambda: len(spawner.children) == 3 or None,
            timeout=5.0,
            interval=0.02,
            message="freed slot is refilled",
        )
        assert spawner.children[2].ref_id == runs[2]


async def test_a_kind_capped_at_zero_is_never_claimed(engine_db) -> None:
    task_ref = _enqueue("clone")
    run_ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="the run is claimed",
        )
        await _passes(worker, 6)

    assert [c.ref_id for c in spawner.children] == [run_ref]
    assert _job(task_ref, "clone").claimed_by is None
    assert worker.held == {"run": 0}


async def _claimed_then_exits(
    code: int,
) -> tuple[uuid.UUID, FakeSpawner, datetime]:
    """The job, the spawner and the db time just before its child exited."""
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})
    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        exited_at = _db_now()
        spawner.children[0].finish(code)
        await async_wait_for(
            lambda: _job(ref).claimed_by is None or None,
            timeout=5.0,
            interval=0.02,
            message="the exit is applied",
        )
        await _passes(worker, 6)
    return ref, spawner, exited_at


def _due_in(job: Job) -> float:
    with new_session() as db:
        return (job.run_after - db.scalar(select(db_now()))).total_seconds()


def _db_now() -> datetime:
    with new_session() as db:
        return db.scalar(select(db_now()))


def _wait_bounds(job: Job, since: datetime) -> tuple[float, float]:
    """The wait the exit set, bounded from below by `since` and from above by now,
    so the time the exit took to apply widens neither bound."""
    return (job.run_after - since).total_seconds(), _due_in(job)


async def test_a_failed_child_backs_off_instead_of_being_reclaimed(engine_db) -> None:
    ref, spawner, exited_at = await _claimed_then_exits(jobs.Outcome.FAILED)

    job = _job(ref)
    assert (job.claimed_by, job.attempts, job.done_at) == (None, 1, None)
    at_least, at_most = _wait_bounds(job, exited_at)
    assert 27 <= at_least
    assert at_most <= 33
    assert len(spawner.children) == 1


async def test_a_crashed_child_backs_off_like_a_failed_one(engine_db) -> None:
    ref, spawner, exited_at = await _claimed_then_exits(-9)

    at_least, at_most = _wait_bounds(_job(ref), exited_at)
    assert 27 <= at_least
    assert at_most <= 33
    assert len(spawner.children) == 1


async def test_a_snoozed_child_waits_one_lease_and_gets_its_attempt_back(
    engine_db,
) -> None:
    ref, spawner, _ = await _claimed_then_exits(jobs.Outcome.SNOOZE)

    job = _job(ref)
    assert (job.claimed_by, job.attempts) == (None, 0)
    lease = jobs.LEASE["run"].total_seconds()
    assert lease - 3 <= _due_in(job) <= lease
    assert len(spawner.children) == 1


async def test_a_backed_off_job_is_claimed_again_once_woken(engine_db) -> None:
    ref, spawner, _ = await _claimed_then_exits(jobs.Outcome.FAILED)
    assert len(spawner.children) == 1
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        with new_session() as db:
            jobs.enqueue(db, "run", ref, group_key=None, wake=True)
            db.commit()
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="woken job is claimed",
        )

    assert [c.attempts for c in spawner.children] == [1, 2]


async def test_a_child_exiting_with_its_job_done_is_not_reclaimed(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        _mark_done("run", ref)
        spawner.children[0].finish(0)
        await async_wait_for(
            lambda: worker.held == {"run": 0} or None,
            timeout=5.0,
            interval=0.02,
            message="reaped",
        )
        await _passes(worker, 6)

    assert len(spawner.children) == 1


async def test_a_lease_reclaimed_elsewhere_terminates_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        with new_session() as db:
            job = jobs.open_job(db, "run", ref)
            assert job is not None
            job.claimed_by = uuid.uuid4()
            db.commit()
        await async_wait_for(
            lambda: child.terminated or None,
            timeout=5.0,
            interval=0.02,
            message="the child is terminated",
        )
        await async_wait_for(
            lambda: worker.held["run"] == 0 or None,
            timeout=5.0,
            interval=0.02,
            message="the child is reaped",
        )

    assert len(spawner.children) == 1
    assert _job(ref).claimed_by is not None


def _expire_lease(job_id: uuid.UUID) -> None:
    with new_session() as db:
        db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_until=db_now(-timedelta(seconds=1)))
        )
        db.commit()


async def test_a_lapsed_lease_still_ours_is_reacquired_and_the_child_kept(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})
    me = uuid.uuid4()

    async with _running(worker, me):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        job_id = _job(ref).id
        _expire_lease(job_id)
        await async_wait_for(
            lambda: not _lease_expired(job_id) or None,
            timeout=5.0,
            interval=0.02,
            message="the lease is re-acquired",
        )
        await _passes(worker, 4)
        assert not child.terminated
        assert worker.held["run"] == 1

    assert _job(ref).claimed_by == me


async def test_a_lapsed_own_job_is_not_claimed_again_with_free_capacity(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(
        spawner,
        caps={"run": 2, "task": 0},
        timing=replace(TIMING, heartbeat_interval=INTERVAL * 12),
    )
    me = uuid.uuid4()

    async with _running(worker, me):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        job_id = _job(ref).id
        _expire_lease(job_id)
        await _passes(worker, 6)
        assert len(spawner.children) == 1
        await async_wait_for(
            lambda: not _lease_expired(job_id) or None,
            timeout=5.0,
            interval=0.02,
            message="the lease is re-acquired",
        )
        assert len(spawner.children) == 1
        assert not child.terminated
        assert worker.held["run"] == 1
        assert _job(ref).attempts == 1


async def test_a_lapsed_lease_with_a_done_job_leaves_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        _expire_lease(_job(ref).id)
        _mark_done("run", ref)
        await _passes(worker, 8)
        assert not child.terminated
        assert worker.held["run"] == 1


async def test_a_done_jobs_grace_is_not_pushed_back_by_later_renewals(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(
        spawner,
        caps={"run": 1, "task": 0},
        timing=replace(TIMING, done_grace=INTERVAL * 4),
    )

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        _mark_done("run", ref)
        await async_wait_for(
            lambda: child.terminated or None,
            timeout=5.0,
            interval=0.02,
            message="the grace fires",
        )


async def test_a_failed_spawn_leaves_the_lease_to_expire(engine_db) -> None:
    ref = _enqueue("run")
    attempts: list[int] = []

    async def failing(job: Job) -> FakeChild:
        attempts.append(job.attempts)
        raise OSError("no fork")

    worker = _worker(failing, caps={"run": 1, "task": 0})  # type: ignore[arg-type]
    async with _running(worker):
        await async_wait_for(
            lambda: attempts or None,
            timeout=5.0,
            interval=0.02,
            message="a spawn is attempted",
        )
        await _passes(worker, 10)

    assert attempts == [1]
    assert not _lease_expired(_job(ref).id)


async def test_a_slow_tick_does_not_delay_renewals(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enqueue("run")
    renewals: list[float] = []
    real = jobs.renew

    def spy(db, job_id, claimed_by, *args, **kwargs):
        renewals.append(time.monotonic())
        return real(db, job_id, claimed_by, *args, **kwargs)

    monkeypatch.setattr(jobs, "renew", spy)
    release = threading.Event()
    spawner = FakeSpawner()
    worker = _worker(
        spawner,
        caps={"run": 1, "task": 0},
        tick_interval=INTERVAL,
        phases=_reap_only(lambda: release.wait(10)),
    )

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        await async_wait_for(
            lambda: len(renewals) >= 4 or None,
            timeout=5.0,
            interval=0.02,
            message="renewals keep coming",
        )
        release.set()
    gaps = [b - a for a, b in itertools.pairwise(renewals)]
    assert max(gaps) < INTERVAL * 6


async def test_a_worker_on_a_fake_clock_renews_as_the_clock_advances(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enqueue("run")
    renewals: list[float] = []
    real = jobs.renew

    sleeps_at_renewal: list[int] = []

    def spy(db, job_id, claimed_by, *args, **kwargs):
        renewals.append(clock.now)
        sleeps_at_renewal.append(len(sleeps))
        return real(db, job_id, claimed_by, *args, **kwargs)

    monkeypatch.setattr(jobs, "renew", spy)
    clock = FakeClock()
    timing = fast_timing(clock, heartbeat_interval=10.0, inloop_heartbeat_interval=10.0)
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0}, timing=timing)
    # The loop schedules the next heartbeat after the renewal returns, so the
    # clock may only move once that iteration has reached its sleep.
    sleeps: list[None] = []
    real_sleep = worker._sleep

    async def counting_sleep() -> None:
        sleeps.append(None)
        await real_sleep()

    monkeypatch.setattr(worker, "_sleep", counting_sleep)

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        assert renewals == []
        clock.advance(10.0)
        await async_wait_for(
            lambda: len(renewals) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="the heartbeat is due",
        )
        assert renewals == [10.0]
        await async_wait_for(
            lambda: len(sleeps) > sleeps_at_renewal[0] or None,
            timeout=5.0,
            interval=0.02,
            message="the loop scheduled the next",
        )
        clock.advance(10.0)
        await async_wait_for(
            lambda: len(renewals) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the next heartbeat is due",
        )


async def test_stop_is_prompt_with_a_tick_in_flight(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()  # set only after the stop

    def blocked_reap() -> None:
        started.set()
        release.wait(10)

    worker = _worker(
        FakeSpawner(), tick_interval=INTERVAL, phases=_reap_only(blocked_reap)
    )
    task = asyncio.create_task(worker.run())
    try:
        await async_wait_for(
            lambda: started.is_set() or None,
            timeout=5.0,
            interval=0.02,
            message="tick started",
        )
        worker.request_stop()
        await asyncio.wait_for(task, timeout=2)
    finally:
        release.set()


async def test_a_job_finishing_between_the_owner_read_and_reclaim_is_left(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})
    me = uuid.uuid4()
    real = jobs.reclaim

    def finishing(db, job_id, claimed_by, *args, **kwargs):
        _mark_done("run", ref)
        return real(db, job_id, claimed_by, *args, **kwargs)

    async with _running(worker, me):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        monkeypatch.setattr(jobs, "reclaim", finishing)
        _expire_lease(_job(ref).id)
        await async_wait_for(
            lambda: _job(ref).done_at is not None or None,
            timeout=5.0,
            interval=0.02,
            message="the job finishes",
        )
        await _passes(worker, 8)
        assert not child.terminated
        assert worker.held["run"] == 1


async def test_a_done_job_leaves_its_child_alone(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        child = spawner.children[0]
        _mark_done("run", ref)
        await _passes(worker, 10)
        assert not child.terminated
        assert worker.held["run"] == 1
        child.finish(0)
        await async_wait_for(
            lambda: worker.held["run"] == 0 or None,
            timeout=5.0,
            interval=0.02,
            message="the child exits by itself",
        )

    assert not child.terminated


async def test_a_cancel_flag_on_a_run_child_is_left_to_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        with new_session() as db:
            jobs.request_cancel(db, "run", ref)
            db.commit()
        await _passes(worker, 10)
        assert not spawner.children[0].terminated


async def test_request_stop_terminates_and_releases_before_children_exit(
    engine_db,
) -> None:
    refs = [_enqueue("run"), _enqueue("clone")]
    spawner = FakeSpawner(exit_on_terminate=False)
    worker = _worker(spawner)
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(spawner.children) == 2 or None,
        timeout=5.0,
        interval=0.02,
        message="both claimed",
    )
    job_ids = [_job(refs[0]).id, _job(refs[1], "clone").id]

    worker.request_stop()
    await async_wait_for(
        lambda: all(_lease_expired(j) for j in job_ids) or None,
        timeout=5.0,
        interval=0.02,
        message="leases released at once",
    )
    assert all(c.terminated for c in spawner.children)
    assert not task.done()

    for child in spawner.children:
        child.finish(-15)
    await asyncio.wait_for(task, timeout=5)

    assert all(_lease_expired(j) for j in job_ids)
    assert worker.held == {"run": 0, "task": 0}


async def test_a_child_that_exited_during_stop_is_released_once(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enqueue("run")
    _enqueue("run")
    spawner = FakeSpawner()
    released: list[list[uuid.UUID]] = []
    real = jobs.release

    def spy(db, job_ids, claimed_by, **kwargs):
        released.append(list(job_ids))
        return real(db, job_ids, claimed_by, **kwargs)

    monkeypatch.setattr(jobs, "release", spy)
    worker = _worker(spawner)
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(spawner.children) == 2 or None,
        timeout=5.0,
        interval=0.02,
        message="both claimed",
    )

    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)

    flat = [j for batch in released for j in batch]
    assert sorted(flat) == sorted(set(flat))
    assert len(flat) == 2


async def test_stop_refunds_only_the_attempt_of_a_live_child(engine_db) -> None:
    crashed_ref, live_ref = _enqueue("run"), _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner)
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(spawner.children) == 2 or None,
        timeout=5.0,
        interval=0.02,
        message="both claimed",
    )
    crashed = next(c for c in spawner.children if c.ref_id == crashed_ref)

    crashed.finish(1)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)

    assert _job(crashed_ref).attempts == 1
    assert _job(live_ref).attempts == 0


async def test_stop_kills_a_child_that_ignores_terminate(
    engine_db,
) -> None:
    _enqueue("run")
    spawner = FakeSpawner(exit_on_terminate=False)
    worker = _worker(spawner, timing=replace(TIMING, stop_grace=0.2))
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(spawner.children) == 1 or None,
        timeout=5.0,
        interval=0.02,
        message="claimed",
    )

    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)

    assert spawner.children[0].terminated
    assert spawner.children[0].killed


def _running_run() -> uuid.UUID:
    with new_session() as db:
        project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
        backend = ComputeBackendRow(
            name=f"b-{uuid.uuid4().hex[:6]}", type=BackendType.SLURM_SSH, is_active=True
        )
        db.add_all([project, backend])
        db.flush()
        run = Run(
            id=uuid.uuid4(),
            project_id=project.id,
            backend_id=backend.id,
            workflow="https://example.invalid/workflow.git",
            status=RunStatus.RUNNING,
        )
        db.add(run)
        jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
        db.commit()
        return run.id


async def test_a_second_worker_adopts_a_stopped_workers_run_within_a_claim_interval(
    engine_db,
) -> None:
    run_id = _running_run()
    before = _job(run_id)
    spawner_a, spawner_b = FakeSpawner(), FakeSpawner()
    worker_a = _worker(spawner_a, kinds=frozenset({"run"}))
    worker_b = _worker(spawner_b, kinds=frozenset({"run"}))
    a_id, b_id = uuid.uuid4(), uuid.uuid4()

    async with _running(worker_a, a_id) as task_a:
        await async_wait_for(
            lambda: len(spawner_a.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="A holds the run",
        )
        async with _running(worker_b, b_id):
            await _passes(worker_b, 6)
            assert spawner_b.children == []
            assert _job(run_id).claimed_by == a_id

            worker_a.request_stop()
            await asyncio.wait_for(task_a, timeout=5)
            stopped_at = asyncio.get_running_loop().time()
            await async_wait_for(
                lambda: len(spawner_b.children) == 1 or None,
                timeout=5.0,
                interval=0.02,
                message="B adopts the run",
            )
            elapsed = asyncio.get_running_loop().time() - stopped_at

    # One claim pass plus the DB round trips, not the 60 s lease.
    assert elapsed < INTERVAL * 20
    adopted = spawner_b.children[0]
    assert adopted.ref_id == run_id
    assert adopted.attempts == 1
    after = _job(run_id)
    assert after.claimed_by == b_id
    assert after.id == before.id
    with new_session() as db:
        run = db.get(Run, run_id)
        assert run is not None
        assert run.status is RunStatus.RUNNING
        assert run.completed_at is None
        assert run.status_reason is None


async def test_the_tick_runs_at_its_own_interval(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks: list[float] = []

    spawner = FakeSpawner()
    worker = _worker(
        spawner,
        tick_interval=0.2,
        phases=_reap_only(lambda: ticks.append(time.monotonic())),
    )

    async with _running(worker):
        await async_wait_for(
            lambda: len(ticks) >= 3 or None,
            timeout=5,
            interval=0.02,
            message="three ticks",
        )
        _enqueue("run")
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claims continue",
        )

    gaps = [b - a for a, b in itertools.pairwise(ticks)]
    assert all(gap >= 0.15 for gap in gaps)


async def test_a_raising_reap_fails_the_tick_but_the_worker_keeps_ticking(
    engine_db,
) -> None:
    calls: list[None] = []

    def failing_reap() -> None:
        calls.append(None)
        msg = "boom-reap"
        raise RuntimeError(msg)

    worker = _worker(FakeSpawner(), tick_interval=0.05, phases=_reap_only(failing_reap))

    async with _running(worker):
        await async_wait_for(
            lambda: len(calls) >= 3 or None,
            timeout=5.0,
            interval=0.02,
            message="three ticks",
        )

    assert worker.tick_health.consecutive_failures >= 2
    assert worker.tick_health.passes == 0


async def test_no_tick_before_its_interval(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks: list[None] = []
    worker = _worker(
        FakeSpawner(),
        tick_interval=1000.0,
        phases=_reap_only(lambda: ticks.append(None)),
    )

    async with _running(worker):
        await _passes(worker, 6)

    assert ticks == []


async def test_the_default_spawner_runs_the_child_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    async def fake_spawn(argv, *, env):
        seen["argv"] = list(argv)
        seen["env"] = env
        return object()

    monkeypatch.setattr(loop, "spawn_service", fake_spawn)
    job = Job(id=uuid.uuid4(), kind="clone", ref_id=uuid.uuid4())

    await loop.spawn_child(job)

    assert seen["argv"] == [
        sys.executable,
        "-m",
        "pypsa_app.worker.child",
        "clone",
        str(job.ref_id),
    ]


async def test_a_child_exiting_zero_with_its_job_open_is_released_for_reclaim(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await async_wait_for(
            lambda: len(spawner.children) == 1 or None,
            timeout=5.0,
            interval=0.02,
            message="claimed",
        )
        spawner.children[0].finish(jobs.Outcome.SETTLED)
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the open job is claimed again without a backoff",
        )

    assert _job(ref).run_after is None


def _child_exit_code(job_kind: str, ref_id: uuid.UUID) -> int:
    settings = settings_module.current()
    env = {
        **os.environ,
        "MODE": settings.mode,
        "DATA_DIR": str(settings.data_dir),
    }
    return subprocess.run(
        [sys.executable, "-m", "pypsa_app.worker.child", job_kind, str(ref_id)],
        env=env,
        check=False,
        timeout=120,
        capture_output=True,
    ).returncode


def test_the_publish_child_exits_snooze_for_a_live_run_and_failed_on_a_raise(
    store_env,
) -> None:
    db, _user, project = store_env
    if db.get_bind().dialect.name != "sqlite":
        pytest.skip("the child reads the database from its environment")
    _queued_run(db, project, _backend(db))
    db.commit()

    assert _child_exit_code("publish", project.id) == jobs.Outcome.SNOOZE
    assert _child_exit_code("publish", uuid.uuid4()) == jobs.Outcome.FAILED


async def test_stop_applies_the_outcome_of_a_child_that_exited_unreaped(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})
    task = asyncio.create_task(worker.run())
    await async_wait_for(
        lambda: len(spawner.children) == 1 or None,
        timeout=5.0,
        interval=0.02,
        message="claimed",
    )

    exited_at = _db_now()
    spawner.children[0].finish(jobs.Outcome.FAILED)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)

    job = _job(ref)
    assert (job.claimed_by, job.attempts) == (None, 1)
    at_least, at_most = _wait_bounds(job, exited_at)
    assert 27 <= at_least
    assert at_most <= 33
