"""The `delivery` job: the in-loop runner that wakes a session on its monitors."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING

from pypsa_app.backend.services.agent.announce import (
    announce_messages,
    announce_monitors,
)
from pypsa_app.backend.services.agent.resume import deliver

if TYPE_CHECKING:
    from pypsa_app.backend.inloop import InLoopRunner, JobRef, JobSignals
    from pypsa_app.backend.services.agent.session_log import SessionLog
    from pypsa_app.worker.jobs import Runtime


async def run_delivery(job: JobRef, signals: JobSignals, *, log: SessionLog) -> None:
    """The in-loop runner of a claimed ``delivery`` job, publishing what it wrote."""
    del signals
    ids = await asyncio.to_thread(deliver, job.ref_id)
    if ids:
        await announce_messages(log, ids)
        await announce_monitors(log, job.ref_id)


def entry(runtime: Runtime) -> InLoopRunner:
    """The `delivery` runner, bound to the host's session log."""
    return functools.partial(run_delivery, log=runtime.log)
