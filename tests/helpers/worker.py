"""A worker loop running in the test's own event loop, serving the agent's runners."""

from __future__ import annotations

import asyncio
import contextlib
from functools import partial
from typing import TYPE_CHECKING
from unittest import mock

from pypsa_app.backend.agent.turn_job import run_turn
from pypsa_app.backend.services.agent.resume import run_delivery
from pypsa_app.backend.services.reports.cell_job import run_cell_run
from pypsa_app.worker import loop
from pypsa_app.worker.loop import Worker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from pypsa_app.backend.settings import JobKind
    from runner.calls.runtime import CallSurface

CLAIM_INTERVAL = 0.05
INLOOP_HEARTBEAT = 0.1
STOP_WAIT = 30.0


def inloop_runners(
    *,
    log: TurnLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> dict[JobKind, InLoopRunner]:
    """The `turn`, `cell_run` and `delivery` runners over a log and call surface."""
    return {
        "turn": partial(run_turn, log=log, exec=exec),
        "cell_run": partial(run_cell_run, exec=exec),
        "delivery": run_delivery,
    }


@contextlib.asynccontextmanager
async def serving_worker(
    *,
    kinds: frozenset[JobKind],
    log: TurnLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
    caps: Mapping[JobKind, int] | None = None,
    claim_interval: float = CLAIM_INTERVAL,
) -> AsyncIterator[Worker]:
    """Run a `Worker` of ``kinds`` with the agent's runners until the block ends.

    Claims every ``claim_interval`` (50 ms by default) and renews in-loop leases
    every 100 ms, so a cancel flag reaches a runner quickly.
    """
    worker = Worker(
        kinds=kinds,
        caps=caps or dict.fromkeys(kinds, 2),
        tick_interval=1000.0,
        reconcile=False,
        runners=inloop_runners(log=log, exec=exec),
        claim_interval=claim_interval,
    )
    with mock.patch.object(loop, "INLOOP_HEARTBEAT_INTERVAL", INLOOP_HEARTBEAT):
        task = asyncio.create_task(worker.run())
        try:
            yield worker
        finally:
            worker.request_stop()
            await asyncio.wait_for(task, timeout=STOP_WAIT)
