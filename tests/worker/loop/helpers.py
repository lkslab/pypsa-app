"""Fake children, spawner and runner, and the worker builders for the loop tests."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import uuid
import weakref
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend import jobs, jobs_nudge
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.liveness import as_instance
from pypsa_app.backend.models import (
    Job,
)
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.worker.loop import JobSignals, Worker
from pypsa_app.worker.tick import REAL_PHASES, TickPhases
from pypsa_app.worker.timing import REAL, Timing
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import pytest

    from pypsa_app.backend.settings import JobKind
    from pypsa_app.worker import loop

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
        top_up_wallets=int,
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
    worker = Worker(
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
    _PASSES[worker] = 0
    real_sleep = worker._sleep

    async def counted() -> None:
        _PASSES[worker] += 1
        await real_sleep()

    worker._sleep = counted  # type: ignore[method-assign]
    return worker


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


_PASSES: weakref.WeakKeyDictionary[Worker, int] = weakref.WeakKeyDictionary()


async def _passes(worker: Worker, n: int = 6) -> None:
    """Wait until ``worker``'s loop has run ``n`` more passes (each ends in its
    claim wait), the observable behind "gave the loop time to act"."""
    target = _PASSES[worker] + n
    await async_wait_for(
        lambda: _PASSES[worker] >= target or None,
        timeout=10.0,
        interval=0.01,
        message=f"the loop ran {n} more passes",
    )


async def _parked(worker: Worker) -> None:
    """Wait until ``worker`` has finished its first pass and entered its claim wait."""
    await async_wait_for(
        lambda: _PASSES[worker] >= 1 or None,
        timeout=10.0,
        interval=0.01,
        message="the loop reached its claim wait",
    )


async def _nudge_waiter() -> object:
    """The waiter the loop currently parks on, to tell it from a later one.
    `_sleep` registers it one loop iteration after the pass counter moves."""
    nudge = jobs_nudge.current()
    assert isinstance(nudge, MemoryJobNudge)
    return await async_wait_for(
        lambda: nudge._waiter, timeout=5.0, interval=0.01, message="the loop parked"
    )


async def _nudge_seen(before: object) -> None:
    """Wait until the loop has consumed the nudge published after `before` and
    parked again without a claim: only then does `wait` register a fresh waiter.
    On a regression the new waiter appears after the full pass, claim included."""
    nudge = jobs_nudge.current()
    assert isinstance(nudge, MemoryJobNudge)
    await async_wait_for(
        lambda: (nudge._waiter is not None and nudge._waiter != before) or None,
        timeout=5.0,
        interval=0.01,
        message="the nudge is consumed",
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


class _BrokenNudge:
    def publish(self, kind: JobKind) -> None:
        return None

    async def wait(self, limit: float, kinds: object) -> None:
        msg = "nudge broke"
        raise RuntimeError(msg)

    async def aclose(self) -> None:
        return None


ALL_KINDS: frozenset[JobKind] = frozenset({"run", "task", "turn"})
ALL_CAPS: dict[JobKind, int] = {"run": 2, "task": 2, "turn": 2}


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
