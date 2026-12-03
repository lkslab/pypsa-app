"""The lifespan, what the process does between starting and stopping."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI
from sqlalchemy import text

from pypsa_app.backend import jobs_nudge, liveness, spa
from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.auth import session
from pypsa_app.backend.auth.authenticate import ensure_system_user
from pypsa_app.backend.cache import CacheProbe, get_cache_service
from pypsa_app.backend.database import DatabaseProbe, get_engine, new_session
from pypsa_app.backend.infrastructure import check_server_infrastructure
from pypsa_app.backend.jobs_nudge import build_job_nudge
from pypsa_app.backend.migrations import prepare_database
from pypsa_app.backend.observability.health import (
    Check,
    Probe,
    SkippedProbe,
    healthy,
    unhealthy,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.execution.local import (
    LocalExecutorProbe,
    build_local_exec,
)
from pypsa_app.backend.services.llm import allowed_models, sync_on_boot
from pypsa_app.backend.services.runs.backend_sync import load_configured_backends
from pypsa_app.backend.services.runs.exec_host import (
    ExecHostHealthProbe,
    verify_exec_host_runtime,
)
from pypsa_app.backend.settings import Capacity, settings
from pypsa_app.worker.tick import ReconcileProbe

if TYPE_CHECKING:
    from pypsa_app.worker.loop import Worker

logger = logging.getLogger(__name__)


def _prepare_database() -> None:
    """Migrate, verify the connection, and seed the implicit user if there is one."""
    prepare_database()

    db = new_session()
    try:
        db.execute(text("SELECT 1"))
        logger.info("Database ready")
        if not settings.auth_enabled:
            ensure_system_user(db)
    finally:
        db.close()


def _start_auth() -> None:
    """Open the session store when auth is enabled."""
    if not settings.auth_enabled:
        logger.info("Authentication disabled")
        return

    if not get_cache_service().ping():
        msg = (
            "Session based auth requires Redis. "
            "Set REDIS_URL and ensure Redis is running."
        )
        raise RuntimeError(msg)

    # Connect now so a bad Redis configuration fails at startup.
    session.get_session_store()


async def _sync_backends() -> None:
    """Sync configured backends into the DB."""
    if settings.is_local:
        logger.info("Local runs enabled, executing from the jobs table")
    elif settings.exec_runtime != "disabled":
        logger.info("Server-mode runs enabled, executing on the exec host")

    db = new_session()
    try:
        rows = load_configured_backends(db)
    finally:
        db.close()
    if not any(row.is_active for row in rows):
        logger.info("No compute backends configured")


async def _sync_agent_models() -> None:
    """Seed the model catalogue from an env-set connection, off the turn hot path."""

    def sync() -> None:
        with new_session() as db:
            sync_on_boot(db)

    await asyncio.to_thread(sync)


async def _verify_subagent_models() -> None:
    """Refuse boot when AGENT_SUBAGENT_MODELS names an unknown subagent or model."""
    # The registry fills when the primary module loads.
    from pypsa_app.backend.agent import primary  # noqa: F401, PLC0415
    from pypsa_app.backend.agent.subagents import (  # noqa: PLC0415
        REGISTRY,
        verify_subagent_models,
    )

    def read() -> list[str]:
        with new_session() as db:
            return allowed_models(db)

    verify_subagent_models(
        settings.agent_subagent_models, REGISTRY, await asyncio.to_thread(read)
    )


def _verify_workflow_profiles() -> None:
    """Refuse boot when a manifest's specs name a key the app does not know."""
    from pypsa_app.backend.services.study.specs import (  # noqa: PLC0415
        check_profile_keys,
    )
    from pypsa_app.backend.workflows.profile import profiles  # noqa: PLC0415

    check_profile_keys(profiles())


def _start_liveness(kinds: Sequence[Capacity]) -> asyncio.Task[None]:
    """Register this process as an instance serving ``kinds``, and start its heartbeat.

    An api serves none, local mode passes its in-process worker's kinds.
    """
    liveness.register(kinds)
    return asyncio.create_task(liveness.run_heartbeat_loop())


async def _stop_liveness(task: asyncio.Task[None]) -> None:
    """Stop the heartbeat, then drop the instance row so its rows get reaped."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    try:
        liveness.deregister()
    except Exception:
        logger.warning(
            "Instance deregister failed, the reaper will settle it",
            exc_info=True,
            extra={"instance_id": str(liveness.current_instance_id())},
        )


async def _stop_settings_watch(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _abort_boot(app: FastAPI, heartbeat_task: asyncio.Task[None]) -> None:
    """Undo what a failed boot started: worker, heartbeat, its row."""
    await _stop_settings_watch(app.state.settings_watch)
    await _stop_worker(app)
    await _stop_liveness(heartbeat_task)
    await app.state.session_log.aclose()
    await app.state.job_nudge.aclose()


class WorkerProbe:
    """Whether the worker is up: the loop task locally, `Instance` rows on a server."""

    name = "worker"

    def __init__(
        self,
        *,
        local_task: Callable[[], asyncio.Task[None] | None],
        kinds: Sequence[Capacity],
    ) -> None:
        self._local_task = local_task
        self._kinds = kinds

    @staticmethod
    def _missing_kind(kinds: Sequence[Capacity]) -> Capacity | None:
        with new_session() as db:
            return next(
                (k for k in kinds if not liveness.live_worker_exists(db, k)), None
            )

    async def check(self) -> Check:
        if settings.is_local:
            task = self._local_task()
            if task is None:
                return unhealthy("worker loop not started")
            if task.done():
                if not task.cancelled() and (exc := task.exception()) is not None:
                    return unhealthy(f"worker loop crashed: {exc!r}")
                return unhealthy("worker loop stopped")
            return healthy("in-process")
        missing = await asyncio.to_thread(self._missing_kind, self._kinds)
        if missing is not None:
            return unhealthy(f"no live worker serves {missing}")
        return healthy(",".join(self._kinds))


def _log_worker_exit(task: asyncio.Task[None]) -> None:
    """Log a worker loop that died of an exception, so a crash is not silent."""
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.error("Worker loop crashed", exc_info=exc)


def build_worker(app: FastAPI) -> "Worker | None":
    """The in-process worker local mode runs, None on a server.

    Imported here, so a server-mode api never loads the agent or the worker loop.
    """
    if not settings.is_local:
        return None
    from pypsa_app.worker.host import build_worker as host_build_worker  # noqa: PLC0415
    from pypsa_app.worker.jobs import Runtime  # noqa: PLC0415

    # Built per lifespan so a second one never shares this one's lock set.
    app.state.local_exec = build_local_exec(settings)
    return host_build_worker(
        Runtime(app.state.session_log, app.state.local_exec.surface()),
        nudge=app.state.job_nudge,
        factory=app.state.worker_factory,
    )


def install_health_probes(app: FastAPI) -> None:
    """Pick the `/health` probes for this deployment shape, in report order.

    A dependency the shape does not use is a `SkippedProbe`, so the report keeps every
    key.
    """
    available: dict[Capacity, bool] = {
        "run": settings.runs_enabled,
        "task": True,
        "turn": True,
    }
    caps = settings.worker_caps
    kinds: tuple[Capacity, ...] = tuple(
        kind
        for kind, usable in available.items()
        if usable and kind in settings.worker_kind_set and caps[kind] > 0
    )
    exec_host: Probe = (
        ExecHostHealthProbe()
        if settings.exec_active and not settings.is_local
        else SkippedProbe("exec_host")
    )
    local_executor: Probe = (
        LocalExecutorProbe(lambda: app.state.local_exec)
        if settings.is_local
        else SkippedProbe("local_executor")
    )
    reconcile: Probe = (
        ReconcileProbe(
            lambda: app.state.worker.tick_health if app.state.worker else None
        )
        if settings.is_local
        else SkippedProbe("reconcile")
    )
    app.state.health_probes = [
        DatabaseProbe(),
        CacheProbe(),
        WorkerProbe(local_task=lambda: app.state.worker_task, kinds=kinds),
        exec_host,
        local_executor,
        reconcile,
    ]


async def _stop_worker(app: FastAPI) -> None:
    """Ask the in-process worker to stop and wait for its loop to finish."""
    worker, task = app.state.worker, app.state.worker_task
    if worker is None or task is None:
        return
    worker.request_stop()
    await asyncio.gather(task, return_exceptions=True)
    app.state.worker_task = None


def make_lifespan() -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan for the installed settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        check_server_infrastructure(settings)
        logger.info(
            "Starting PyPSA Web App API %s against %s",
            __version__,
            settings.database_url,
        )

        if not spa.SPA_INDEX.exists():
            logger.warning(
                "No built frontend found, / will answer 503 until one exists. "
                "Build it with: %s",
                spa.BUILD_COMMAND,
            )

        _verify_workflow_profiles()
        _prepare_database()
        _start_auth()
        # Local mode hands this same nudge to its in-process worker.
        nudge = build_job_nudge(settings)
        jobs_nudge.install(nudge)
        app.state.job_nudge = nudge

        # A limiter that cannot count does not limit, so refuse to serve.
        if app.state.rate_limiter is not None and not (
            await app.state.rate_limiter.storage.check()
        ):
            msg = f"Rate limit storage unreachable at {settings.redis_url}"
            raise RuntimeError(msg)

        # Built per entry, so a second lifespan never inherits a stopped worker.
        worker = build_worker(app)
        app.state.worker = worker
        heartbeat_task = _start_liveness(sorted(worker.capped) if worker else ())
        app.state.settings_watch = asyncio.create_task(runtime_settings.watch(nudge))
        try:
            await _sync_backends()
            await _sync_agent_models()
            await _verify_subagent_models()

            await verify_exec_host_runtime(settings)

            # Assistant monitors settle in the worker's tick, so it runs without runs.
            if worker is not None:
                worker_task = asyncio.create_task(worker.run())
                worker_task.add_done_callback(_log_worker_exit)
                app.state.worker_task = worker_task
                logger.info(
                    "Worker started, tick every %ss (runs %s)",
                    settings.run_sync_interval,
                    "enabled" if settings.runs_enabled else "disabled",
                )

            yield
        except BaseException:
            await _abort_boot(app, heartbeat_task)
            raise

        logger.info("Shutting down PyPSA Web App API")
        await _stop_settings_watch(app.state.settings_watch)
        await _stop_worker(app)
        await _stop_liveness(heartbeat_task)
        await app.state.session_log.aclose()
        await app.state.job_nudge.aclose()
        get_engine().dispose()
        logger.info("Shutdown complete")

    return lifespan
