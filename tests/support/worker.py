"""A worker loop running in the test's own event loop, serving the agent's runners."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.worker.jobs import Runtime, runners
from pypsa_app.worker.loop import Worker
from pypsa_app.worker.timing import REAL, Timing
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.services.agent.session_log import SessionLog
    from pypsa_app.backend.settings import JobKind
    from runner.calls.runtime import CallSurface

CLAIM_INTERVAL = 0.05
INLOOP_HEARTBEAT = 0.1
STOP_WAIT = 30.0


def inloop_runners(
    *,
    log: SessionLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> dict[JobKind, InLoopRunner]:
    """The `turn`, `cell_run` and `delivery` runners over a log and call surface."""
    return runners(Runtime(log, exec))


class IdleWorker(Worker):
    """A worker whose loop claims and ticks nothing, it only waits to be stopped."""

    async def run(self) -> None:
        await self._stopping.wait()


@contextlib.asynccontextmanager
async def serving_worker(
    *,
    kinds: frozenset[JobKind],
    log: SessionLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
    caps: Mapping[JobKind, int] | None = None,
    claim_interval: float = CLAIM_INTERVAL,
    timing: Timing | None = None,
    turn_stop_grace: float | None = None,
) -> AsyncIterator[Worker]:
    """Run a `Worker` of ``kinds`` with the agent's runners until the block ends.

    In-loop leases renew every 100 ms by default, so a cancel reaches a runner quickly.
    """
    timing = timing or replace(REAL, inloop_heartbeat_interval=INLOOP_HEARTBEAT)
    if turn_stop_grace is not None:
        timing = replace(timing, turn_stop_grace=turn_stop_grace)
    worker = Worker(
        kinds=kinds,
        caps=caps or dict.fromkeys(kinds, 2),
        tick_interval=1000.0,
        reconcile=False,
        log=log,
        runners=inloop_runners(log=log, exec=exec),
        claim_interval=claim_interval,
        timing=timing,
    )
    task = asyncio.create_task(worker.run())
    try:
        yield worker
    finally:
        worker.request_stop()
        await asyncio.wait_for(task, timeout=STOP_WAIT)


async def worker_idle(timeout: float = 5.0) -> None:  # noqa: ASYNC109 poll deadline
    """Wait until a worker finished its pass and parked on the in-memory nudge."""
    nudge = jobs_nudge.current()
    assert isinstance(nudge, MemoryJobNudge)
    await async_wait_for(
        lambda: True if nudge._waiter is not None else None,
        timeout=timeout,
        interval=0.01,
        message="the worker never parked on the nudge",
    )
