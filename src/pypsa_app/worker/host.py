"""The one place a `Worker` is built from settings, for the api and the service."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings
from pypsa_app.worker import loop
from pypsa_app.worker.jobs import Runtime, runners

if TYPE_CHECKING:
    from pypsa_app.backend.jobs_nudge import JobNudge
    from pypsa_app.worker.loop import Worker


def build_worker(runtime: Runtime, *, nudge: JobNudge) -> Worker:
    """A worker serving the configured kinds with the in-loop runners of ``runtime``."""
    # Looked up on the module at call time so tests can swap ``loop.Worker``.
    return loop.Worker(
        kinds=frozenset(settings.worker_kind_set),
        caps=settings.worker_caps,
        tick_interval=settings.run_sync_interval,
        reconcile=settings.runs_enabled,
        log=runtime.log,
        runners=runners(runtime),
        nudge=nudge,
    )
