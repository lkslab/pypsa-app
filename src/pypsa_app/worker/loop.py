"""The worker loop that claims jobs, runs each in a child process or in-loop task and
keeps the leases alive.

Each pass starts the tick when its interval elapsed and the previous tick finished,
renews held leases every ``HEARTBEAT_INTERVAL`` (``INLOOP_HEARTBEAT_INTERVAL`` for
in-loop tasks), reaps exited children and claims jobs while a kind has free capacity.
Every database call runs in a worker thread on its own short session.

A renewal that returns None means the job is done (the child is left to exit), the
lease lapsed on a row still this instance's (re-acquired), or another instance
re-claimed it (child terminated). A child that exits with its job open has its lease
released for the next claim, and a failed spawn leaves the lease to expire.

``run``, ``task`` and ``settle`` jobs run in a child process. ``turn``, ``cell_run`` and
``delivery`` jobs (``INLOOP_KINDS``) run as an asyncio task of a ``runners`` entry,
which gets the job and its ``JobSignals``. ``cancel`` is set when a renewal sees the
cancel flag, ``stop`` when the worker stops. A worker without a runner for an in-loop
kind never claims it. A runner that raises is logged and its job row is left to the
reaper. A lost lease cancels the task.

``request_stop`` stops claiming, terminates every child, releases every held lease at
once as a handover (the claim's attempt is given back) and waits for the children, so
another worker can adopt within one claim interval.
A run child stopped this way writes nothing after ``WorkerStopping``, so the adopter
resumes from the control directory and the run is never cancelled on the backend.
In-loop tasks get ``stop`` and ``TURN_STOP_GRACE`` to finish, then are cancelled.

Between passes the loop waits ``claim_interval`` on the job nudge, which a commit
enqueueing a kind with free capacity ends early. The poll stays the source of truth,
and a nudge that lands mid-pass ends the next wait at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal, Protocol, cast

from pypsa_app.backend import jobs, jobs_nudge
from pypsa_app.backend.database import new_session
from pypsa_app.backend.inloop import InLoopRunner, JobSignals
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import Job
from pypsa_app.backend.process.command import spawn_service
from pypsa_app.backend.services.tasks.queue import settle_cancelled
from pypsa_app.backend.settings import RIDERS
from pypsa_app.backend.tasks.tick import TickHealth, tick_once

if TYPE_CHECKING:
    import uuid
    from datetime import timedelta

    from pypsa_app.backend.jobs_nudge import JobNudge
    from pypsa_app.backend.settings import JobKind

logger = logging.getLogger(__name__)

CLAIM_INTERVAL = 1.0
HEARTBEAT_INTERVAL = 10.0
# In-loop tasks renew faster, so a cancel reaches a turn within seconds.
INLOOP_HEARTBEAT_INTERVAL = 2.0
# Job kinds that run as a task in the worker loop instead of a child process.
INLOOP_KINDS: frozenset[JobKind] = frozenset({"turn", "cell_run", "delivery"})
# How long a stop waits for terminated children to exit before killing them. With
# KILL_AFTER and BACKGROUND_GRACE the whole stop stays under the supervisor's 25 s
# sigint timeout and the compose 30 s stop_grace_period.
STOP_GRACE = 12.0
# How long a terminated child gets before it is killed, and a killed one to be reaped.
KILL_AFTER = 5.0
# How long a stop waits for in-loop tasks before cancelling them.
# With TASK_CANCEL_WAIT and BACKGROUND_GRACE the whole stop stays under 25 s.
TURN_STOP_GRACE = 16.0
# How long a cancelled task gets to settle, a turn's INTERRUPTED write is shielded.
TASK_CANCEL_WAIT = 3.0
# How long a stop waits for in-flight background work (callbacks, tick side effects).
BACKGROUND_GRACE = 4.0
# How long a child whose job finished gets to exit on its own after the renewal
# saw the job done (it is sending its callback).
DONE_GRACE = 30.0


class ChildProcess(Protocol):
    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


Spawner = Callable[[Job], Awaitable[ChildProcess]]


# What a lease renewal found: cancel requested, job done, lease lost, or all well.
LeaseState = Literal["ok", "cancel", "done", "lost"]


async def spawn_child(job: Job) -> ChildProcess:
    """The default spawner: ``python -m pypsa_app.worker.child <kind> <ref_id>``."""
    return await spawn_service(
        [sys.executable, "-m", "pypsa_app.worker.child", job.kind, str(job.ref_id)],
        env={},
    )


@dataclass
class _TaskHeld:
    job_id: uuid.UUID
    kind: JobKind
    ref_id: uuid.UUID
    task: asyncio.Task[None]
    signals: JobSignals


@dataclass
class _Held:
    job_id: uuid.UUID
    kind: JobKind
    ref_id: uuid.UUID
    child: ChildProcess
    waiter: asyncio.Task[int]
    kill_at: float | None = None
    leave_until: float | None = None

    @property
    def terminating(self) -> bool:
        return self.kill_at is not None


class Worker:
    """Claims jobs of ``kinds`` under per-kind ``caps``, supervising the children.

    ``kinds`` is the served subset: kinds capped at 0 and in-loop kinds without a
    ``runners`` entry are dropped. A rider (``RIDERS``) is served whenever its carrier
    is, and counts against the carrier's cap.
    """

    def __init__(  # noqa: PLR0913 keyword-only knobs, tests vary each
        self,
        *,
        kinds: frozenset[JobKind],
        caps: Mapping[JobKind, int],
        tick_interval: float,
        reconcile: bool,
        runners: Mapping[JobKind, InLoopRunner] | None = None,
        spawner: Spawner | None = None,
        claim_interval: float = CLAIM_INTERVAL,
        nudge: JobNudge | None = None,
    ) -> None:
        self._runners: Mapping[JobKind, InLoopRunner] = runners or {}
        capped = frozenset(k for k in kinds if caps.get(k, 0) > 0)
        capped |= frozenset(r for r, carrier in RIDERS.items() if carrier in capped)
        self.kinds = frozenset(
            k for k in capped if k not in INLOOP_KINDS or k in self._runners
        )
        if unserved := sorted(capped - self.kinds):
            logger.info("No runner for %s, not claiming them", ", ".join(unserved))
        self._caps = caps
        self._tick_interval = tick_interval
        self._reconcile = reconcile
        self._spawner = spawner or spawn_child
        self._claim_interval = claim_interval
        self._nudge = nudge or jobs_nudge.current()
        self._held: dict[uuid.UUID, _Held | _TaskHeld] = {}
        self._stopping = asyncio.Event()
        self._background: set[asyncio.Task[object]] = set()
        # Tasks that outlived their cancel; referenced so they are not collected.
        self._abandoned: list[asyncio.Task[None]] = []
        self._tick_task: asyncio.Task[None] | None = None
        self.tick_health = TickHealth()

    @property
    def held(self) -> dict[JobKind, int]:
        """Running children and in-loop tasks per capped kind, a rider counted under
        its carrier, none present as 0."""
        counts: dict[JobKind, int] = dict.fromkeys(
            (k for k in self.kinds if k not in RIDERS), 0
        )
        for held in self._held.values():
            carrier = RIDERS.get(held.kind, held.kind)
            counts[carrier] = counts.get(carrier, 0) + 1
        return counts

    def request_stop(self) -> None:
        """Stop claiming; ``run`` then terminates the children, releases and returns."""
        self._stopping.set()

    async def run(self) -> None:
        """Serve until stopped, then release every lease and wait for the children."""
        now = time.monotonic()
        next_tick = now + self._tick_interval
        next_heartbeat = now + HEARTBEAT_INTERVAL
        next_inloop = now + INLOOP_HEARTBEAT_INTERVAL
        try:
            while not self._stopping.is_set():
                now = time.monotonic()
                if now >= next_tick and (
                    self._tick_task is None or self._tick_task.done()
                ):
                    self._tick_task = asyncio.create_task(self._tick())
                    next_tick = now + self._tick_interval
                if now >= next_heartbeat:
                    await self._renew_children()
                    next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
                if now >= next_inloop:
                    await self._renew_tasks()
                    next_inloop = time.monotonic() + INLOOP_HEARTBEAT_INTERVAL
                await self._enforce_deadlines()
                await self._reap()
                await self._claim()
                await self._sleep()
        finally:
            await self._shutdown()

    async def _sleep(self) -> None:
        """Wait the claim interval, ended early by a nudge for a free kind or a stop."""
        nudged = asyncio.ensure_future(
            self._nudge.wait(self._claim_interval, self._free_kinds())
        )
        stopped = asyncio.ensure_future(self._stopping.wait())
        try:
            await asyncio.wait({nudged, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in (nudged, stopped):
                waiter.cancel()
            await asyncio.gather(nudged, stopped, return_exceptions=True)
        if not nudged.cancelled() and (exc := nudged.exception()) is not None:
            raise exc

    async def _tick(self) -> None:
        try:
            await self._tick_once()
        except Exception:
            logger.warning("Tick failed", exc_info=True)

    async def _tick_once(self) -> None:
        def track(task: asyncio.Task[object]) -> None:
            self._background.add(task)
            task.add_done_callback(self._background.discard)

        await tick_once(self.tick_health, track, reconcile=self._reconcile)

    # -- claiming ---------------------------------------------------------

    def _free_kinds(self) -> list[JobKind]:
        held = self.held
        return [
            k
            for k in self.kinds
            if held.get(RIDERS.get(k, k), 0) < self._caps.get(RIDERS.get(k, k), 0)
        ]

    @staticmethod
    def _claim_one(kinds: list[JobKind], exclude: list[uuid.UUID]) -> Job | None:
        with new_session() as db:
            return claim_job(
                db, kinds=kinds, claimed_by=current_instance_id(), exclude=exclude
            )

    async def _claim(self) -> None:
        while not self._stopping.is_set() and (kinds := self._free_kinds()):
            try:
                job = await asyncio.to_thread(self._claim_one, kinds, list(self._held))
            except Exception:
                logger.warning("Claiming a job failed", exc_info=True)
                return
            if job is None:
                return
            kind = cast("JobKind", job.kind)
            if kind in INLOOP_KINDS:
                signals = JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())
                self._held[job.id] = _TaskHeld(
                    job_id=job.id,
                    kind=kind,
                    ref_id=job.ref_id,
                    task=asyncio.create_task(self._runners[kind](job, signals)),
                    signals=signals,
                )
                continue
            try:
                child = await self._spawner(job)
            except Exception:
                logger.warning(
                    "Spawning a job child failed, the lease is left to expire",
                    exc_info=True,
                    extra={"job_id": str(job.id), "kind": job.kind},
                )
                return
            self._held[job.id] = _Held(
                job_id=job.id,
                kind=kind,
                ref_id=job.ref_id,
                child=child,
                waiter=asyncio.ensure_future(child.wait()),
            )

    # -- leases -----------------------------------------------------------

    @staticmethod
    def _release(job_ids: list[uuid.UUID], *, handover: bool = False) -> int:
        with new_session() as db:
            return jobs.release(db, job_ids, current_instance_id(), handover=handover)

    @staticmethod
    def _renew(job_id: uuid.UUID, lease: timedelta) -> bool | None:
        with new_session() as db:
            return jobs.renew(db, job_id, current_instance_id(), lease)

    @staticmethod
    def _reclaim(job_id: uuid.UUID, lease: timedelta) -> bool:
        with new_session() as db:
            return jobs.reclaim(db, job_id, current_instance_id(), lease)

    @staticmethod
    def _holds_open(held: _Held | _TaskHeld) -> bool:
        """Whether the job row is still open and ours."""
        with new_session() as db:
            job = jobs.open_job(db, held.kind, held.ref_id)
            return job is not None and job.claimed_by == current_instance_id()

    @staticmethod
    def _open_job(held: _Held | _TaskHeld) -> Job | None:
        """The open job row, detached, or None when the job is done."""
        with new_session() as db:
            job = jobs.open_job(db, held.kind, held.ref_id)
            if job is not None:
                db.expunge(job)
            return job

    @staticmethod
    def _settle_cancelled(task_id: uuid.UUID) -> None:
        with new_session() as db:
            settle_cancelled(db, task_id)
            db.commit()

    def _terminate(self, held: _Held) -> None:
        if held.terminating or held.waiter.done():
            return
        held.kill_at = time.monotonic() + KILL_AFTER
        with contextlib.suppress(ProcessLookupError):
            held.child.terminate()

    def _children(self) -> list[_Held]:
        return [h for h in self._held.values() if isinstance(h, _Held)]

    def _tasks(self) -> list[_TaskHeld]:
        return [h for h in self._held.values() if isinstance(h, _TaskHeld)]

    async def _renew_state(self, held: _Held | _TaskHeld) -> LeaseState:
        """Renew the lease; a lapsed own lease is re-acquired."""
        lease = jobs.LEASE[held.kind]
        cancel = await asyncio.to_thread(self._renew, held.job_id, lease)
        if cancel is not None:
            return "cancel" if cancel else "ok"
        job = await asyncio.to_thread(self._open_job, held)
        if job is not None and job.claimed_by == current_instance_id():
            if await asyncio.to_thread(self._reclaim, held.job_id, lease):
                logger.warning(
                    "Lease had lapsed, re-acquired it",
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )
                return "ok"
            # The job may have finished between the read and the reclaim.
            job = await asyncio.to_thread(self._open_job, held)
        return "done" if job is None else "lost"

    async def _renew_tasks(self) -> None:
        for held in self._tasks():
            if held.task.done():
                continue
            try:
                state = await self._renew_state(held)
                if state == "cancel":
                    held.signals.cancel.set()
                elif state == "lost":
                    logger.warning(
                        "Lease lost, cancelling the job task",
                        extra={"job_id": str(held.job_id), "kind": held.kind},
                    )
                    held.task.cancel()
            except Exception:
                logger.warning(
                    "Renewing a lease failed",
                    exc_info=True,
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )

    async def _renew_children(self) -> None:
        for held in self._children():
            if held.terminating or held.waiter.done():
                continue
            try:
                state = await self._renew_state(held)
                if state == "cancel" and held.kind == "task":
                    self._terminate(held)
                    await asyncio.to_thread(self._settle_cancelled, held.ref_id)
                elif state == "done":
                    if held.leave_until is None:
                        held.leave_until = time.monotonic() + DONE_GRACE
                elif state == "lost":
                    logger.warning(
                        "Lease lost, terminating the job child",
                        extra={"job_id": str(held.job_id), "kind": held.kind},
                    )
                    self._terminate(held)
            except Exception:
                logger.warning(
                    "Renewing a lease failed",
                    exc_info=True,
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )

    async def _enforce_deadlines(self) -> None:
        now = time.monotonic()
        for held in self._children():
            if held.waiter.done():
                continue
            if held.kill_at is not None and now >= held.kill_at:
                with contextlib.suppress(ProcessLookupError):
                    held.child.kill()
                held.kill_at = None
                held.leave_until = None
            elif held.leave_until is not None and now >= held.leave_until:
                logger.warning(
                    "A finished job's child did not exit, terminating it",
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )
                held.leave_until = None
                self._terminate(held)

    def _reap_tasks(self) -> None:
        """Drop ended tasks. A raising runner leaves its job to the reaper."""
        for held in [h for h in self._tasks() if h.task.done()]:
            del self._held[held.job_id]
            self._log_task_end(held)

    @staticmethod
    def _log_task_end(held: _TaskHeld) -> None:
        if held.task.cancelled() or (exc := held.task.exception()) is None:
            return
        logger.error(
            "Job runner raised, leaving the job to the reaper",
            exc_info=exc,
            extra={"job_id": str(held.job_id), "kind": held.kind},
        )

    async def _reap(self) -> None:
        self._reap_tasks()
        for held in [h for h in self._children() if h.waiter.done()]:
            del self._held[held.job_id]
            code = held.waiter.result() if not held.waiter.cancelled() else None
            try:
                still_open = await asyncio.to_thread(self._holds_open, held)
                if still_open:
                    logger.info(
                        "Job child exited with its job open, releasing the lease",
                        extra={
                            "job_id": str(held.job_id),
                            "kind": held.kind,
                            "exit_code": code,
                        },
                    )
                    await asyncio.to_thread(self._release, [held.job_id])
            except Exception:
                logger.warning(
                    "Releasing an exited child's lease failed",
                    exc_info=True,
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )

    # -- stopping ---------------------------------------------------------

    @staticmethod
    async def _wait_children(held: list[_Held]) -> None:
        waiters = [item.waiter for item in held]
        if not waiters:
            return
        _, pending = await asyncio.wait(waiters, timeout=STOP_GRACE)
        if pending:
            for item in held:
                if not item.waiter.done():
                    with contextlib.suppress(ProcessLookupError):
                        item.child.kill()
            await asyncio.wait(pending, timeout=KILL_AFTER)

    async def _wait_tasks(self, tasks: list[_TaskHeld]) -> None:
        """Give tasks ``TURN_STOP_GRACE`` after ``stop``, then cancel the rest.

        The leases keep renewing meanwhile, so a cancel still reaches a draining task.
        """
        if not tasks:
            return
        deadline = time.monotonic() + TURN_STOP_GRACE
        pending = {t.task for t in tasks}
        while pending and (left := deadline - time.monotonic()) > 0:
            _, pending = await asyncio.wait(
                pending, timeout=min(left, INLOOP_HEARTBEAT_INTERVAL)
            )
            if pending:
                await self._renew_tasks()
        for task in pending:
            task.cancel()
        if pending:
            _, stuck = await asyncio.wait(pending, timeout=TASK_CANCEL_WAIT)
            if stuck:
                logger.warning(
                    "Job tasks ignored cancellation, abandoning them",
                    extra={
                        "job_ids": [str(t.job_id) for t in tasks if t.task in stuck]
                    },
                )
                self._abandoned.extend(stuck)
        for held in tasks:
            if held.task.done():
                self._log_task_end(held)

    async def _shutdown(self) -> None:
        self._stopping.set()
        tasks = self._tasks()
        for task_held in tasks:
            task_held.signals.stop.set()
        held = self._children()
        for item in held:
            self._terminate(item)
        exited = [item.job_id for item in held if item.waiter.done()]
        live = [item.job_id for item in held if not item.waiter.done()]
        for ids, handover in ((exited, False), (live, True)):
            if not ids:
                continue
            try:
                await asyncio.to_thread(partial(self._release, ids, handover=handover))
            except Exception:
                logger.warning(
                    "Releasing leases on stop failed, they expire on their own",
                    exc_info=True,
                    extra={"job_ids": [str(i) for i in ids]},
                )
        await asyncio.gather(self._wait_children(held), self._wait_tasks(tasks))
        self._held.clear()
        if self._tick_task is not None:
            self._tick_task.cancel()
            await asyncio.gather(self._tick_task, return_exceptions=True)
        if self._background:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*self._background, return_exceptions=True),
                    timeout=BACKGROUND_GRACE,
                )
