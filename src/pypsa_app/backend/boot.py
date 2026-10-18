"""The lifespan, what the process does between starting and stopping."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from pypsa_app.backend import liveness, spa
from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.auth import session
from pypsa_app.backend.auth.authenticate import ensure_system_user
from pypsa_app.backend.cache import CacheProbe, get_cache_service
from pypsa_app.backend.database import DatabaseProbe, get_engine, new_session
from pypsa_app.backend.migrations import run_migrations, verify_schema
from pypsa_app.backend.observability.health import (
    Check,
    Probe,
    SkippedProbe,
    healthy,
    unhealthy,
)
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.endpoint import AgentProbe
from pypsa_app.backend.services.agent.local_process import (
    start_local_agent,
    stop_local_agent,
)
from pypsa_app.backend.services.runs.backend_registry import load_configured_backends
from pypsa_app.backend.services.runs.exec_host import (
    ExecHostHealthProbe,
    verify_exec_host_runtime,
)
from pypsa_app.backend.settings import JobKind, settings
from pypsa_app.backend.tasks.tick import ReconcileProbe
from pypsa_app.worker.loop import Worker

logger = logging.getLogger(__name__)


def _prepare_database() -> None:
    """Migrate, verify the connection, and seed the implicit user if there is one."""
    # The default SQLite file lives here, so the directory must exist first.
    settings.data_dir_path.mkdir(parents=True, exist_ok=True)
    run_migrations()
    # Refuse a schema this build does not describe, before anything else starts.
    verify_schema(get_engine())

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


async def _sync_backend_registry(app: FastAPI) -> None:
    """Sync configured backends into the DB and load the live ones into the registry."""
    if settings.is_local:
        logger.info("Local runs enabled, executing from the jobs table")
    elif settings.exec_runtime != "disabled":
        logger.info("Server-mode runs enabled, executing on the exec host")

    db = new_session()
    try:
        rows = load_configured_backends(db, app.state.backend_registry)
    finally:
        db.close()
    if not any(row.is_active for row in rows):
        logger.info("No compute backends configured")


async def _start_agent_endpoint(app: FastAPI) -> None:
    """Spawn the local agent (local mode) or point at the agent service."""
    if settings.is_local:
        await start_local_agent(app)
        logger.info("Local agent subprocess started")
    elif settings.agent_service_url:
        endpoint.configure(settings.agent_service_url)


def _start_liveness(kinds: Sequence[JobKind]) -> asyncio.Task[None]:
    """Register this process as an instance serving ``kinds``, and start its heartbeat.

    An api serves none. Local mode passes its in-process worker's kinds, which
    claims as this instance, so ``live_worker_exists`` sees it.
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


async def _abort_boot(app: FastAPI, heartbeat_task: asyncio.Task[None]) -> None:
    """Undo what a failed boot started: worker, heartbeat, its row, local agent."""
    await _stop_worker(app)
    await _stop_liveness(heartbeat_task)
    await app.state.turn_log.aclose()
    if settings.is_local:
        await stop_local_agent(app)


class WorkerProbe:
    """Whether the worker is up: the loop task locally, `Instance` rows on a server."""

    name = "worker"

    def __init__(
        self,
        *,
        local_task: Callable[[], asyncio.Task[None] | None],
        kinds: Sequence[JobKind],
    ) -> None:
        self._local_task = local_task
        self._kinds = kinds

    @staticmethod
    def _missing_kind(kinds: Sequence[JobKind]) -> JobKind | None:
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


def build_worker(app: FastAPI) -> Worker | None:
    """The in-process worker local mode runs, None on a server."""
    if not settings.is_local:
        return None
    return Worker(
        kinds=settings.worker_kind_set,
        caps=settings.worker_caps,
        log=app.state.turn_log,
        tick_interval=settings.run_sync_interval,
        reconcile=settings.runs_enabled,
    )


def install_health_probes(app: FastAPI) -> None:
    """Pick the `/health` probes for this deployment shape, in report order.

    A dependency the shape does not use is a `SkippedProbe`, so the report
    keeps every key. Installed once at build, the worker and reconcile probes
    read `app.state.worker` and `app.state.worker_task` when checked.
    """
    kinds: tuple[JobKind, ...] = ("run", "task") if settings.runs_enabled else ("task",)
    agent: Probe = AgentProbe() if settings.agent_enabled else SkippedProbe("agent")
    exec_host: Probe = (
        ExecHostHealthProbe()
        if settings.exec_active or settings.agent_enabled
        else SkippedProbe("exec_host")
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
        agent,
        exec_host,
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

        _prepare_database()
        _start_auth()

        # A limiter that cannot count does not limit, so refuse to serve.
        if app.state.rate_limiter is not None and not (
            await app.state.rate_limiter.storage.check()
        ):
            msg = f"Rate limit storage unreachable at {settings.redis_url}"
            raise RuntimeError(msg)

        # Built per entry, so a second lifespan never inherits a stopped worker.
        worker = build_worker(app)
        app.state.worker = worker
        heartbeat_task = _start_liveness(sorted(worker.kinds) if worker else ())
        try:
            await _start_agent_endpoint(app)
            await _sync_backend_registry(app)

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
        await _stop_worker(app)
        await _stop_liveness(heartbeat_task)
        await app.state.turn_log.aclose()
        if settings.is_local:
            await stop_local_agent(app)
        get_engine().dispose()
        logger.info("Shutdown complete")

    return lifespan
