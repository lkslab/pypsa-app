"""The one place a `Worker` is built from settings, for the api and the service."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs import Runtime, runners
from pypsa_app.worker.loop import Worker

if TYPE_CHECKING:
    from pypsa_app.backend.jobs_nudge import JobNudge

WorkerFactory = Callable[..., Worker]
"""Builds a `Worker` from its keyword arguments, `Worker` itself by default."""


def build_worker(
    runtime: Runtime, *, nudge: JobNudge, factory: WorkerFactory | None = None
) -> Worker:
    """A worker serving the configured kinds with the in-loop runners of ``runtime``."""
    return (factory or Worker)(
        kinds=frozenset(settings.worker_kind_set),
        caps=settings.worker_caps,
        tick_interval=settings.run_sync_interval,
        reconcile=settings.runs_enabled,
        log=runtime.log,
        runners=runners(runtime),
        nudge=nudge,
    )
