"""A worker loop running in the test's own event loop, serving the agent's runners."""

from __future__ import annotations

import asyncio
import contextlib
from functools import partial
from typing import TYPE_CHECKING
from unittest import mock

from pypsa_app.backend.agent.turn_job import run_turn
from pypsa_app.backend.services.reports.cell_job import run_cell_run
from pypsa_app.worker import loop
from pypsa_app.worker.loop import Worker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from pypsa_app.backend.settings import JobKind
    from runner.percall.runtime import ExecRuntime

CLAIM_INTERVAL = 0.05
INLOOP_HEARTBEAT = 0.1
STOP_WAIT = 30.0


def inloop_runners(
    *, log: TurnLog, runtime: ExecRuntime
) -> dict[JobKind, InLoopRunner]:
    """The `turn` and `cell_run` runners over the worker's log and runtime."""
    return {
        "turn": partial(run_turn, log=log, runtime=runtime),
        "cell_run": partial(run_cell_run, runtime=runtime),
    }


@contextlib.asynccontextmanager
async def serving_worker(
    *,
    kinds: frozenset[JobKind],
    log: TurnLog,
    runtime: ExecRuntime,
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
        runners=inloop_runners(log=log, runtime=runtime),
        claim_interval=claim_interval,
    )
    with mock.patch.object(loop, "INLOOP_HEARTBEAT_INTERVAL", INLOOP_HEARTBEAT):
        task = asyncio.create_task(worker.run())
        try:
            yield worker
        finally:
            worker.request_stop()
            await asyncio.wait_for(task, timeout=STOP_WAIT)
