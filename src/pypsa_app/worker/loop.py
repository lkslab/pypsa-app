"""The worker loop that claims jobs, runs each in a child process and keeps the leases
alive.

Each pass starts the tick as its own task when its interval elapsed and the previous
tick finished, renews held leases every ``HEARTBEAT_INTERVAL``, reaps exited children
and claims jobs while a kind has free capacity. Every database call runs in a worker
thread on its own short session, and a claim opens its session with no transaction
begun.

A renewal that returns None means the job is done (the child is sending its callback and
is left to exit), the lease lapsed on a row still this instance's (re-acquired, child
kept), or another instance re-claimed it (child terminated). A child that exits with its
job open has its lease released for the next claim to re-run or adopt, and a failed
spawn leaves the lease to expire.

``request_stop`` stops claiming, terminates every child, releases every held lease at
once as a handover (the claim's attempt is given back) and waits for the children, so
another worker can adopt within one claim interval.
A run child stopped this way writes nothing after ``WorkerStopping``, so the adopter
resumes from the control directory and the run is never cancelled on the backend.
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
from typing import TYPE_CHECKING, Protocol

from pypsa_app.backend import jobs
from pypsa_app.backend.claims import claim_job
from pypsa_app.backend.database import new_session
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import Job
from pypsa_app.backend.process.command import spawn_service
from pypsa_app.backend.services.tasks.queue import settle_cancelled
from pypsa_app.backend.tasks.tick import TickHealth, tick_once

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from pypsa_app.backend.settings import JobKind

logger = logging.getLogger(__name__)

CLAIM_INTERVAL = 1.0
HEARTBEAT_INTERVAL = 10.0
# How long a stop waits for terminated children to exit before killing them. With
# KILL_AFTER and BACKGROUND_GRACE the whole stop stays under the supervisor's 25 s
# sigint timeout and the compose 30 s stop_grace_period.
STOP_GRACE = 12.0
# How long a terminated child gets before it is killed, and a killed one to be reaped.
KILL_AFTER = 5.0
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


async def spawn_child(job: Job) -> ChildProcess:
    """The default spawner: ``python -m pypsa_app.worker.child <kind> <ref_id>``."""
    return await spawn_service(
        [sys.executable, "-m", "pypsa_app.worker.child", job.kind, str(job.ref_id)],
        env={},
    )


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

    ``kinds`` is the served subset: kinds capped at 0 are dropped.
    """

    def __init__(
        self,
        *,
        kinds: frozenset[JobKind],
        caps: Mapping[JobKind, int],
        log: TurnLog,
        tick_interval: float,
        reconcile: bool,
        spawner: Spawner | None = None,
        claim_interval: float = CLAIM_INTERVAL,
    ) -> None:
        self.kinds = frozenset(k for k in kinds if caps.get(k, 0) > 0)
        self._caps = caps
        self._log = log
        self._tick_interval = tick_interval
        self._reconcile = reconcile
        self._spawner = spawner or spawn_child
        self._claim_interval = claim_interval
        self._held: dict[uuid.UUID, _Held] = {}
        self._stopping = asyncio.Event()
        self._background: set[asyncio.Task[object]] = set()
        self._tick_task: asyncio.Task[None] | None = None
        self.tick_health = TickHealth()

    @property
    def held(self) -> dict[JobKind, int]:
        """Running children per kind, a kind with none present as 0."""
        counts: dict[JobKind, int] = dict.fromkeys(self.kinds, 0)
        for held in self._held.values():
            counts[held.kind] = counts.get(held.kind, 0) + 1
        return counts

    def request_stop(self) -> None:
        """Stop claiming; ``run`` then terminates the children, releases and returns."""
        self._stopping.set()

    async def run(self) -> None:
        """Serve until stopped, then release every lease and wait for the children."""
        now = time.monotonic()
        next_tick = now + self._tick_interval
        next_heartbeat = now + HEARTBEAT_INTERVAL
        try:
            while not self._stopping.is_set():
                now = time.monotonic()
                if now >= next_tick and (
                    self._tick_task is None or self._tick_task.done()
                ):
                    self._tick_task = asyncio.create_task(self._tick())
                    next_tick = now + self._tick_interval
                if now >= next_heartbeat:
                    await self._renew_all()
                    next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
                await self._enforce_deadlines()
                await self._reap()
                await self._claim()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._stopping.wait(), timeout=self._claim_interval
                    )
        finally:
            await self._shutdown()

    async def _tick(self) -> None:
        try:
            await self._tick_once()
        except Exception:
            logger.warning("Tick failed", exc_info=True)

    async def _tick_once(self) -> None:
        def track(task: asyncio.Task[object]) -> None:
            self._background.add(task)
            task.add_done_callback(self._background.discard)

        await tick_once(self.tick_health, self._log, track, reconcile=self._reconcile)

    # -- claiming ---------------------------------------------------------

    def _free_kinds(self) -> list[JobKind]:
        held = self.held
        return [k for k in self.kinds if held.get(k, 0) < self._caps.get(k, 0)]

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
                kind=job.kind,  # type: ignore[arg-type]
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
    def _renew(job_id: uuid.UUID) -> bool | None:
        with new_session() as db:
            return jobs.renew(db, job_id, current_instance_id())

    @staticmethod
    def _reclaim(job_id: uuid.UUID) -> bool:
        with new_session() as db:
            return jobs.reclaim(db, job_id, current_instance_id())

    @staticmethod
    def _holds_open(held: _Held) -> bool:
        """Whether the job row is still open and ours."""
        with new_session() as db:
            job = jobs.open_job(db, held.kind, held.ref_id)
            return job is not None and job.claimed_by == current_instance_id()

    @staticmethod
    def _open_job(held: _Held) -> Job | None:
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

    async def _renew_all(self) -> None:
        for held in list(self._held.values()):
            if held.terminating or held.waiter.done():
                continue
            try:
                cancel = await asyncio.to_thread(self._renew, held.job_id)
                if cancel is None:
                    await self._on_renew_none(held)
                elif cancel and held.kind == "task":
                    self._terminate(held)
                    await asyncio.to_thread(self._settle_cancelled, held.ref_id)
            except Exception:
                logger.warning(
                    "Renewing a lease failed",
                    exc_info=True,
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )

    async def _on_renew_none(self, held: _Held) -> None:
        """Done leaves the child to exit, a lapsed own lease is re-acquired."""
        job = await asyncio.to_thread(self._open_job, held)
        if job is not None and job.claimed_by == current_instance_id():
            if await asyncio.to_thread(self._reclaim, held.job_id):
                logger.warning(
                    "Lease had lapsed, re-acquired it",
                    extra={"job_id": str(held.job_id), "kind": held.kind},
                )
                return
            # The job may have finished between the read and the reclaim.
            job = await asyncio.to_thread(self._open_job, held)
        if job is None:
            if held.leave_until is None:
                held.leave_until = time.monotonic() + DONE_GRACE
            return
        logger.warning(
            "Lease lost, terminating the job child",
            extra={"job_id": str(held.job_id), "kind": held.kind},
        )
        self._terminate(held)

    async def _enforce_deadlines(self) -> None:
        now = time.monotonic()
        for held in list(self._held.values()):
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

    async def _reap(self) -> None:
        for held in [h for h in self._held.values() if h.waiter.done()]:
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

    async def _shutdown(self) -> None:
        self._stopping.set()
        held = list(self._held.values())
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
        waiters = [item.waiter for item in held]
        if waiters:
            _, pending = await asyncio.wait(waiters, timeout=STOP_GRACE)
            if pending:
                for item in held:
                    if not item.waiter.done():
                        with contextlib.suppress(ProcessLookupError):
                            item.child.kill()
                await asyncio.wait(pending, timeout=KILL_AFTER)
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
