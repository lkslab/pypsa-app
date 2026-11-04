"""The worker loop over the real database with in-process fake children.

``engine_db`` runs every test on sqlite and, with ``TEST_POSTGRES_URL``, on
postgres. A fake spawner stands in for the subprocess: a child "runs" until the
test finishes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import sys
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select, update

from pypsa_app.backend import jobs
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.liveness import as_instance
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
from pypsa_app.worker.loop import JobSignals, Worker
from pypsa_app.worker.tick import REAL_PHASES, TickPhases
from pypsa_app.worker.timing import REAL, Timing
from tests.helpers.timing import FakeClock, fast_timing
from tests.helpers.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from pypsa_app.backend.settings import JobKind

INTERVAL = 0.05
# The wall clock with every renewal every INTERVAL, tests override single fields.
TIMING = replace(REAL, heartbeat_interval=INTERVAL, inloop_heartbeat_interval=INTERVAL)


class FakeChild:
    """A child that runs until ``finish`` is called."""

    def __init__(self, job: Job, *, exit_on_terminate: bool = True) -> None:
        self.job_id = job.id
        self.kind = job.kind
        self.ref_id = job.ref_id
        self.attempts = job.attempts
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._exit_on_terminate = exit_on_terminate
        self._exited = asyncio.Event()

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode

    def finish(self, code: int = 0) -> None:
        self.returncode = code
        self._exited.set()

    def terminate(self) -> None:
        self.terminated = True
        if self._exit_on_terminate:
            self.finish(-15)

    def kill(self) -> None:
        self.killed = True
        self.finish(-9)


class FakeSpawner:
    def __init__(self, *, exit_on_terminate: bool = True) -> None:
        self.children: list[FakeChild] = []
        self._exit_on_terminate = exit_on_terminate

    async def __call__(self, job: Job) -> FakeChild:
        child = FakeChild(job, exit_on_terminate=self._exit_on_terminate)
        self.children.append(child)
        return child

    def alive(self) -> list[FakeChild]:
        return [c for c in self.children if c.returncode is None]


def _reap_only(reap: Callable[[], None]) -> TickPhases:
    """Phases whose ``reap`` is ``reap`` and whose other phases do nothing."""

    async def sweep() -> list:
        return []

    async def announce(log: object, session_id: uuid.UUID) -> None:
        del log, session_id

    return TickPhases(
        reap=reap,
        sweep_stuck_runs=sweep,
        evaluate_armed=set,
        announce_monitors=announce,
    )


def _worker(
    spawner: FakeSpawner,
    *,
    kinds: frozenset[JobKind] = frozenset({"run", "task"}),
    caps: dict[JobKind, int] | None = None,
    tick_interval: float = 1000.0,
    runners: dict[JobKind, loop.InLoopRunner] | None = None,
    claim_interval: float = INTERVAL,
    timing: Timing = TIMING,
    phases: TickPhases = REAL_PHASES,
) -> Worker:
    return Worker(
        kinds=kinds,
        caps=caps or {"run": 2, "task": 2},
        tick_interval=tick_interval,
        reconcile=False,
        log=MemorySessionLog(),
        runners=runners,
        spawner=spawner,
        claim_interval=claim_interval,
        timing=timing,
        phases=phases,
    )


@contextlib.asynccontextmanager
async def _running(
    worker: Worker, instance: uuid.UUID | None = None
) -> AsyncIterator[asyncio.Task[None]]:
    """Run ``worker`` as a task (as ``instance`` when given), stop it on exit."""
    ctx = as_instance(instance) if instance else contextlib.nullcontext()
    with ctx:
        task = asyncio.create_task(worker.run())
    try:
        yield task
    finally:
        worker.request_stop()
        await asyncio.wait_for(task, timeout=10)


_ORDER = itertools.count()


def _enqueue(kind: JobKind = "run", *, ref_id: uuid.UUID | None = None) -> uuid.UUID:
    ref = ref_id or uuid.uuid4()
    with new_session() as db:
        job = jobs.enqueue(db, kind, ref, group_key=None)
        db.flush()
        # The server clock ties within a second on SQLite, so pin the claim order.
        job.created_at = datetime(2030, 1, 1) + timedelta(  # noqa: DTZ001
            milliseconds=next(_ORDER)
        )
        db.commit()
    return ref


def _job(ref_id: uuid.UUID, kind: JobKind = "run") -> Job:
    with new_session() as db:
        job = db.scalars(
            select(Job).where(Job.kind == kind, Job.ref_id == ref_id)
        ).one()
        db.expunge(job)
        return job


def _mark_done(kind: JobKind, ref_id: uuid.UUID) -> None:
    with new_session() as db:
        jobs.mark_done(db, kind, ref_id)
        db.commit()


async def _until(
    predicate: Callable[[], object],
    what: str,
    timeout: float = 5.0,  # noqa: ASYNC109 poll deadline
):
    return await async_wait_for(
        lambda: predicate() or None, timeout=timeout, interval=0.02, message=what
    )


def _lease_expired(job_id: uuid.UUID) -> bool:
    with new_session() as db:
        return bool(
            db.scalar(
                select(Job.id).where(Job.id == job_id, Job.lease_until <= db_now())
            )
        )


def _count_claims(monkeypatch: pytest.MonkeyPatch) -> list[list[JobKind]]:
    """Record the kinds of every claim query the worker runs from now on."""
    calls: list[list[JobKind]] = []
    claim_one = Worker._claim_one

    def counting(kinds: list[JobKind], exclude: list[uuid.UUID]) -> Job | None:
        calls.append(kinds)
        return claim_one(kinds, exclude)

    monkeypatch.setattr(Worker, "_claim_one", staticmethod(counting))
    return calls


async def test_an_enqueue_wakes_the_worker_before_the_poll(engine_db) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, claim_interval=60.0)

    async with _running(worker):
        await asyncio.sleep(0.2)
        await asyncio.to_thread(_enqueue, "run")
        committed = time.monotonic()
        await _until(lambda: spawner.children, "the run is claimed", timeout=5.0)
        assert time.monotonic() - committed < 0.1


async def test_a_nudge_for_an_unserved_kind_runs_no_claim_query(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _worker(
        FakeSpawner(), kinds=frozenset({"run"}), caps={"run": 2}, claim_interval=60.0
    )

    async with _running(worker):
        await asyncio.sleep(0.2)
        calls = _count_claims(monkeypatch)
        await asyncio.to_thread(_enqueue, "turn")
        await asyncio.sleep(0.3)
        assert calls == []


async def test_a_nudge_for_a_full_kind_runs_no_claim_query(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"run"}), caps={"run": 1})
    _enqueue("run")

    async with _running(worker):
        await _until(lambda: spawner.children, "the first run is claimed")
        worker._claim_interval = 60.0
        await asyncio.sleep(0.2)
        calls = _count_claims(monkeypatch)
        await asyncio.to_thread(_enqueue, "run")
        await asyncio.sleep(0.3)
        assert calls == []


async def test_request_stop_ends_a_long_claim_wait(engine_db) -> None:
    worker = _worker(FakeSpawner(), claim_interval=60.0)
    task = asyncio.create_task(worker.run())
    await asyncio.sleep(0.2)

    worker.request_stop()

    await asyncio.wait_for(task, timeout=1.0)


class _BrokenNudge:
    def publish(self, kind: JobKind) -> None:
        return None

    async def wait(self, limit: float, kinds: object) -> None:
        msg = "nudge broke"
        raise RuntimeError(msg)

    async def aclose(self) -> None:
        return None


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
        await _until(lambda: len(spawner.children) == 2, "two runs claimed")
        await asyncio.sleep(INTERVAL * 6)
        assert len(spawner.children) == 2
        assert worker.held == {"run": 2}
        assert {c.ref_id for c in spawner.children} == set(runs[:2])
        assert _job(runs[2]).claimed_by is None
        assert _job(task_ref, "clone").claimed_by is None

        first = spawner.children[0]
        _mark_done("run", first.ref_id)
        first.finish(0)
        await _until(lambda: len(spawner.children) == 3, "freed slot is refilled")
        assert spawner.children[2].ref_id == runs[2]


async def test_a_kind_capped_at_zero_is_never_claimed(engine_db) -> None:
    task_ref = _enqueue("clone")
    run_ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "the run is claimed")
        await asyncio.sleep(INTERVAL * 6)

    assert [c.ref_id for c in spawner.children] == [run_ref]
    assert _job(task_ref, "clone").claimed_by is None
    assert worker.held == {"run": 0}


async def test_a_child_exiting_with_its_job_open_releases_the_lease(
    engine_db,
) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        spawner.children[0].finish(1)
        await _until(lambda: len(spawner.children) == 2, "re-claimed after release")

    assert [c.attempts for c in spawner.children] == [1, 2]
    assert {c.ref_id for c in spawner.children} == {ref}


async def test_a_child_exiting_with_its_job_done_is_not_reclaimed(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        _mark_done("run", ref)
        spawner.children[0].finish(0)
        await _until(lambda: worker.held == {"run": 0}, "reaped")
        await asyncio.sleep(INTERVAL * 6)

    assert len(spawner.children) == 1


async def test_a_lease_reclaimed_elsewhere_terminates_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        with new_session() as db:
            job = jobs.open_job(db, "run", ref)
            assert job is not None
            job.claimed_by = uuid.uuid4()
            db.commit()
        await _until(lambda: child.terminated, "the child is terminated")
        await _until(lambda: worker.held["run"] == 0, "the child is reaped")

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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        job_id = _job(ref).id
        _expire_lease(job_id)
        await _until(lambda: not _lease_expired(job_id), "the lease is re-acquired")
        await asyncio.sleep(INTERVAL * 4)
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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        job_id = _job(ref).id
        _expire_lease(job_id)
        await asyncio.sleep(INTERVAL * 6)
        assert len(spawner.children) == 1
        await _until(lambda: not _lease_expired(job_id), "the lease is re-acquired")
        assert len(spawner.children) == 1
        assert not child.terminated
        assert worker.held["run"] == 1
        assert _job(ref).attempts == 1


async def test_a_lapsed_lease_with_a_done_job_leaves_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        _expire_lease(_job(ref).id)
        _mark_done("run", ref)
        await asyncio.sleep(INTERVAL * 8)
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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        _mark_done("run", ref)
        await _until(lambda: child.terminated, "the grace fires")


async def test_a_failed_spawn_leaves_the_lease_to_expire(engine_db) -> None:
    ref = _enqueue("run")
    attempts: list[int] = []

    async def failing(job: Job) -> FakeChild:
        attempts.append(job.attempts)
        raise OSError("no fork")

    worker = _worker(failing, caps={"run": 1, "task": 0})  # type: ignore[arg-type]
    async with _running(worker):
        await _until(lambda: attempts, "a spawn is attempted")
        await asyncio.sleep(INTERVAL * 10)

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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        await _until(lambda: len(renewals) >= 4, "renewals keep coming")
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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        assert renewals == []
        clock.advance(10.0)
        await _until(lambda: len(renewals) == 1, "the heartbeat is due")
        assert renewals == [10.0]
        await _until(
            lambda: len(sleeps) > sleeps_at_renewal[0], "the loop scheduled the next"
        )
        clock.advance(10.0)
        await _until(lambda: len(renewals) == 2, "the next heartbeat is due")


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
        await _until(started.is_set, "tick started")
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
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        monkeypatch.setattr(jobs, "reclaim", finishing)
        _expire_lease(_job(ref).id)
        await _until(lambda: _job(ref).done_at is not None, "the job finishes")
        await asyncio.sleep(INTERVAL * 8)
        assert not child.terminated
        assert worker.held["run"] == 1


async def test_a_done_job_leaves_its_child_alone(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        child = spawner.children[0]
        _mark_done("run", ref)
        await asyncio.sleep(INTERVAL * 10)
        assert not child.terminated
        assert worker.held["run"] == 1
        child.finish(0)
        await _until(lambda: worker.held["run"] == 0, "the child exits by itself")

    assert not child.terminated


async def test_a_cancel_flag_on_a_run_child_is_left_to_the_child(engine_db) -> None:
    ref = _enqueue("run")
    spawner = FakeSpawner()
    worker = _worker(spawner, caps={"run": 1, "task": 0})

    async with _running(worker):
        await _until(lambda: len(spawner.children) == 1, "claimed")
        with new_session() as db:
            jobs.request_cancel(db, "run", ref)
            db.commit()
        await asyncio.sleep(INTERVAL * 10)
        assert not spawner.children[0].terminated


async def test_request_stop_terminates_and_releases_before_children_exit(
    engine_db,
) -> None:
    refs = [_enqueue("run"), _enqueue("clone")]
    spawner = FakeSpawner(exit_on_terminate=False)
    worker = _worker(spawner)
    task = asyncio.create_task(worker.run())
    await _until(lambda: len(spawner.children) == 2, "both claimed")
    job_ids = [_job(refs[0]).id, _job(refs[1], "clone").id]

    worker.request_stop()
    await _until(
        lambda: all(_lease_expired(j) for j in job_ids), "leases released at once"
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
    await _until(lambda: len(spawner.children) == 2, "both claimed")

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
    await _until(lambda: len(spawner.children) == 2, "both claimed")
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
    await _until(lambda: len(spawner.children) == 1, "claimed")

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
        await _until(lambda: len(spawner_a.children) == 1, "A holds the run")
        async with _running(worker_b, b_id):
            await asyncio.sleep(INTERVAL * 6)
            assert spawner_b.children == []
            assert _job(run_id).claimed_by == a_id

            worker_a.request_stop()
            await asyncio.wait_for(task_a, timeout=5)
            stopped_at = asyncio.get_running_loop().time()
            await _until(lambda: len(spawner_b.children) == 1, "B adopts the run")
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
        await _until(lambda: len(ticks) >= 3, "three ticks", timeout=5)
        _enqueue("run")
        await _until(lambda: len(spawner.children) == 1, "claims continue")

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
        await _until(lambda: len(calls) >= 3, "three ticks")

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
        await asyncio.sleep(INTERVAL * 6)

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


# -- in-loop kinds ---------------------------------------------------------

ALL_KINDS: frozenset[JobKind] = frozenset({"run", "task", "turn", "cell_run"})
ALL_CAPS: dict[JobKind, int] = {"run": 2, "task": 2, "turn": 2, "cell_run": 2}


class FakeRunner:
    """An in-loop runner that waits on ``release`` and records what it was given."""

    def __init__(self, *, raises: bool = False, ignore_stop: bool = False) -> None:
        self.calls: list[tuple[Job, JobSignals]] = []
        self.release = asyncio.Event()
        self.cancelled = 0
        self._raises = raises
        self._ignore_stop = ignore_stop

    async def __call__(self, job: Job, signals: JobSignals) -> None:
        self.calls.append((job, signals))
        if self._raises:
            msg = "runner failed"
            raise RuntimeError(msg)
        try:
            if self._ignore_stop:
                await self.release.wait()
            else:
                await asyncio.wait(
                    [
                        asyncio.ensure_future(self.release.wait()),
                        asyncio.ensure_future(signals.stop.wait()),
                    ],
                    return_when=asyncio.FIRST_COMPLETED,
                )
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        with new_session() as db:
            jobs.mark_done(db, job.kind, job.ref_id)  # type: ignore[arg-type]
            db.commit()


def _inloop_worker(
    runner: FakeRunner,
    spawner: FakeSpawner | None = None,
    *,
    kinds: frozenset[JobKind] = ALL_KINDS,
    caps: dict[JobKind, int] | None = None,
    kind: JobKind = "turn",
    timing: Timing = TIMING,
) -> Worker:
    return _worker(
        spawner or FakeSpawner(),
        kinds=kinds,
        caps=caps or ALL_CAPS,
        runners={kind: runner},
        timing=timing,
    )


async def test_an_in_loop_kind_is_claimed_up_to_its_cap_and_never_above(
    engine_db,
) -> None:
    for _ in range(3):
        _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner, caps={**ALL_CAPS, "turn": 2})

    async with _running(worker):
        await _until(lambda: len(runner.calls) == 2, "two turns claimed")
        await asyncio.sleep(INTERVAL * 6)
        assert len(runner.calls) == 2
        assert worker.held["turn"] == 2
        runner.release.set()
        await _until(lambda: len(runner.calls) == 3, "the third turn after a free slot")


async def test_a_worker_without_a_runner_never_claims_the_kind(engine_db) -> None:
    ref = _enqueue("turn")
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=ALL_KINDS, caps=ALL_CAPS)
    assert worker.kinds == {"run", "clone", "settle", "reconcile"}

    async with _running(worker):
        await asyncio.sleep(INTERVAL * 6)

    assert spawner.children == []
    assert _job(ref, "turn").claimed_by is None


async def test_the_cancel_flag_reaches_the_runner_within_one_heartbeat(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner)

    async with _running(worker):
        await _until(lambda: len(runner.calls) == 1, "claimed")
        signals = runner.calls[0][1]
        assert not signals.cancel.is_set()
        with new_session() as db:
            jobs.request_cancel(db, "turn", ref)
            db.commit()
        await _until(signals.cancel.is_set, "the cancel flag is set")
        assert not signals.stop.is_set()
        runner.release.set()


async def test_a_lost_lease_cancels_the_runner_task(engine_db) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner(ignore_stop=True)
    worker = _inloop_worker(runner)

    async with _running(worker):
        await _until(lambda: len(runner.calls) == 1, "claimed")
        with new_session() as db:
            job = jobs.open_job(db, "turn", ref)
            assert job is not None
            job.claimed_by = uuid.uuid4()
            db.commit()
        await _until(lambda: runner.cancelled == 1, "the runner is cancelled")
        await _until(lambda: worker.held["turn"] == 0, "the handle is dropped")

    assert _job(ref, "turn").claimed_by is not None


async def test_a_runner_that_raises_leaves_its_job_open_and_claiming_goes_on(
    engine_db, caplog: pytest.LogCaptureFixture
) -> None:
    first = _enqueue("turn")
    runner = FakeRunner(raises=True)
    worker = _inloop_worker(runner, caps={**ALL_CAPS, "turn": 1})

    async with _running(worker):
        await _until(lambda: len(runner.calls) == 1, "claimed")
        await _until(lambda: worker.held["turn"] == 0, "the handle is dropped")
        job = _job(first, "turn")
        assert job.done_at is None
        assert job.claimed_by is not None
        second = _enqueue("turn")
        await _until(lambda: len(runner.calls) == 2, "the next turn is claimed")

    assert {c[0].ref_id for c in runner.calls} == {first, second}
    assert any(str(_job(first, "turn").id) in str(r.__dict__) for r in caplog.records)


async def test_stop_signals_first_and_awaits_a_runner_inside_the_grace(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner()
    worker = _inloop_worker(runner)
    task = asyncio.create_task(worker.run())
    await _until(lambda: len(runner.calls) == 1, "claimed")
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
    await _until(lambda: len(runner.calls) == 1 and len(spawner.children) == 1, "both")
    signals = runner.calls[0][1]

    started = time.monotonic()
    worker.request_stop()
    await _until(lambda: spawner.children[0].terminated, "the child is terminated")
    assert time.monotonic() - started < 0.3
    assert signals.stop.is_set()
    assert runner.cancelled == 0
    spawner.children[0].finish(-15)
    await asyncio.wait_for(task, timeout=5)

    assert runner.cancelled == 1
    assert time.monotonic() - started >= 0.3
    assert worker.held == {"run": 0, "task": 0, "turn": 0, "cell_run": 0}


async def test_a_cancel_during_the_drain_grace_reaches_the_runner(
    engine_db,
) -> None:
    ref = _enqueue("turn")
    runner = FakeRunner(ignore_stop=True)
    worker = _inloop_worker(runner, timing=replace(TIMING, turn_stop_grace=5.0))
    task = asyncio.create_task(worker.run())
    await _until(lambda: len(runner.calls) == 1, "claimed")
    signals = runner.calls[0][1]

    worker.request_stop()
    await _until(signals.stop.is_set, "the drain started")
    with new_session() as db:
        jobs.request_cancel(db, "turn", ref)
        db.commit()
    await _until(signals.cancel.is_set, "the cancel reached the draining runner")
    runner.release.set()
    await asyncio.wait_for(task, timeout=5)


# -- riders, settle under task, delivery under turn ----------------------------


async def test_a_settle_job_waits_for_a_task_child_under_the_task_cap(
    engine_db,
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"task"}), caps={"task": 1})
    task_ref = _enqueue("clone")

    async with _running(worker):
        await _until(lambda: spawner.children, "the task is claimed")
        settle_ref = _enqueue("settle")
        await asyncio.sleep(0.3)
        assert len(spawner.children) == 1
        assert _job(settle_ref, "settle").claimed_by is None

        _mark_done("clone", task_ref)
        spawner.children[0].finish()
        await _until(lambda: len(spawner.children) == 2, "the settle is claimed")
        assert spawner.children[1].kind == "settle"
        assert spawner.children[1].ref_id == settle_ref


async def test_a_settle_job_is_not_claimed_by_a_worker_without_task(
    engine_db,
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"run"}), caps={"run": 2, "task": 2})
    ref = _enqueue("settle")

    async with _running(worker):
        await asyncio.sleep(0.3)

    assert spawner.children == []
    assert _job(ref, "settle").claimed_by is None
    assert "settle" not in worker.kinds


async def test_a_settle_job_counts_against_the_task_cap(engine_db) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"task"}), caps={"task": 1})
    _enqueue("settle")
    _enqueue("clone")

    async with _running(worker):
        await _until(lambda: spawner.children, "the settle is claimed")
        await asyncio.sleep(0.3)
        assert len(spawner.children) == 1
        assert worker.held == {"task": 1}


async def test_delivery_is_served_only_with_a_runner(engine_db) -> None:
    async def runner(job: Job, signals: JobSignals) -> None:
        return None

    caps: dict[JobKind, int] = {"turn": 1}
    bare = _worker(FakeSpawner(), kinds=frozenset({"turn"}), caps=caps)
    assert "delivery" not in bare.kinds
    only_turn = _worker(
        FakeSpawner(), kinds=frozenset({"turn"}), caps=caps, runners={"turn": runner}
    )
    assert "delivery" not in only_turn.kinds
    both = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps=caps,
        runners={"turn": runner, "delivery": runner},
    )
    assert {"turn", "delivery"} <= both.kinds


async def test_a_delivery_waits_for_a_running_turn_under_the_turn_cap(
    engine_db,
) -> None:
    turn_runner = FakeRunner()
    delivery_runner = FakeRunner()
    delivery_runner.release.set()
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps={"turn": 1},
        runners={"turn": turn_runner, "delivery": delivery_runner},
    )
    _enqueue("turn")

    async with _running(worker):
        await _until(lambda: turn_runner.calls, "the turn is claimed")
        delivery_ref = _enqueue("delivery")
        await asyncio.sleep(INTERVAL * 6)
        assert delivery_runner.calls == []
        assert _job(delivery_ref, "delivery").claimed_by is None
        assert worker.held == {"turn": 1}

        turn_runner.release.set()
        await _until(lambda: delivery_runner.calls, "the delivery after the turn ends")
        assert delivery_runner.calls[0][0].ref_id == delivery_ref


async def test_a_worker_without_a_delivery_runner_never_claims_one(
    engine_db,
) -> None:
    runner = FakeRunner()
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps={"turn": 2},
        runners={"turn": runner},
    )
    ref = _enqueue("delivery")

    async with _running(worker):
        await asyncio.sleep(INTERVAL * 6)

    assert runner.calls == []
    assert _job(ref, "delivery").claimed_by is None
