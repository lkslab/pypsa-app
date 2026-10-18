"""A worker loop running in the test's own event loop, serving the agent's runners."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING
from unittest import mock

from pypsa_app.backend.agent.runners import agent_runners

from pypsa_app.worker import loop
from pypsa_app.worker.loop import Worker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
    from pypsa_app.backend.settings import JobKind
    from runner.percall.runtime import ExecRuntime

CLAIM_INTERVAL = 0.05
INLOOP_HEARTBEAT = 0.1
STOP_WAIT = 30.0


@contextlib.asynccontextmanager
async def serving_worker(
    *,
    kinds: frozenset[JobKind],
    log: TurnLog,
    runtime: ExecRuntime,
    registry: BackendRegistry,
    caps: Mapping[JobKind, int] | None = None,
) -> AsyncIterator[Worker]:
    """Run a `Worker` of ``kinds`` with the agent's runners until the block ends.

    Claims every 50 ms and renews in-loop leases every 100 ms, so a cancel flag
    reaches a runner within a tick. Leaving the block stops the worker and waits
    for its tasks.
    """
    worker = Worker(
        kinds=kinds,
        caps=caps or dict.fromkeys(kinds, 2),
        log=log,
        tick_interval=1000.0,
        reconcile=False,
        runners=agent_runners(log=log, runtime=runtime, registry=registry),
        claim_interval=CLAIM_INTERVAL,
    )
    with mock.patch.object(loop, "INLOOP_HEARTBEAT_INTERVAL", INLOOP_HEARTBEAT):
        task = asyncio.create_task(worker.run())
        try:
            yield worker
        finally:
            worker.request_stop()
            await asyncio.wait_for(task, timeout=STOP_WAIT)
