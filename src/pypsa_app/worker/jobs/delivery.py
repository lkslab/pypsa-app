"""The `delivery` job: the in-loop runner that wakes a session on its monitors."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pypsa_app.backend.services.agent.resume import deliver

if TYPE_CHECKING:
    from pypsa_app.backend.inloop import InLoopRunner, JobRef, JobSignals
    from pypsa_app.worker.jobs import Runtime


async def run_delivery(job: JobRef, signals: JobSignals) -> None:
    """The in-loop runner of a claimed ``delivery`` job."""
    del signals
    await asyncio.to_thread(deliver, job.ref_id)


def entry(runtime: Runtime) -> InLoopRunner:
    """The `delivery` runner, which needs nothing from the host."""
    del runtime
    return run_delivery
