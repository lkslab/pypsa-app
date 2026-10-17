"""The lifespan, what the process does between starting and stopping."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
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
from pypsa_app.backend.observability.health import Probe, SkippedProbe
from pypsa_app.backend.observability.metrics import build_registry
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.local_process import (
    start_local_agent,
    stop_local_agent,
)
from pypsa_app.backend.services.runs.backend_registry import (
    RunsProbe,
    load_configured_backends,
)
from pypsa_app.backend.services.runs.limits import ensure_run_limits
from pypsa_app.backend.services.runs.spawners import AgentProbe, verify_agent_runtime
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.serving import (
    LocalWorkerProbe,
    PrefectProbe,
    ServerWorkerProbe,
)
from pypsa_app.backend.tasks.tick import ReconcileProbe, run_tick_loop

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
    """Sync configured backends into the DB and load the live ones into the registry.

    Only local mode starts a Prefect server here.
    """
    if settings.is_local:
        app.state.local_prefect.start()
        logger.info("Local runs enabled, executing as Prefect flows")
    elif settings.run_runtime != "disabled":
        logger.info("Server-mode local runs enabled, executing on the worker's host")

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


def _start_liveness() -> asyncio.Task[None]:
    """Register this process as an instance and start its own heartbeat task."""
    liveness.register()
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
    """Undo what a failed boot started, the heartbeat, its row and the local agent."""
    await _stop_liveness(heartbeat_task)
    await app.state.turn_log.aclose()
    if settings.is_local:
        await stop_local_agent(app)


def install_health_probes(app: FastAPI) -> None:
    """Pick the `/health` probes for this deployment shape, in report order.

    A dependency the shape does not use is a `SkippedProbe`, so the report
    keeps every key. Needs `app.state.local_prefect` and `app.state.tick_health`.
    """
    prefect: Probe = (
        SkippedProbe("prefect")
        if settings.prefect_embedded or not settings.runs_enabled
        else PrefectProbe()
    )
    worker: Probe
    if settings.prefect_embedded:
        worker = LocalWorkerProbe(app.state.local_prefect)
    elif settings.runs_enabled:
        worker = ServerWorkerProbe()
    else:
        worker = SkippedProbe("worker")
    agent: Probe = AgentProbe() if settings.agent_enabled else SkippedProbe("agent")
    app.state.health_probes = [
        DatabaseProbe(),
        CacheProbe(),
        prefect,
        worker,
        agent,
        RunsProbe(),
        ReconcileProbe(app.state.tick_health),
    ]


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

        heartbeat_task = _start_liveness()
        try:
            await _start_agent_endpoint(app)
            await _sync_backend_registry(app)

            # An unreachable Prefect API must fail boot, or microvm runs go uncounted.
            if not settings.is_local and settings.runs_enabled:
                try:
                    await ensure_run_limits(slots=settings.run_vm_slots)
                except Exception as exc:
                    msg = (
                        "Prefect API unreachable, cannot create the run VM "
                        "concurrency limits"
                    )
                    raise RuntimeError(msg) from exc

            # Refuse to boot when the agent reports another runtime than configured.
            await verify_agent_runtime(settings)

            # Assistant monitors settle through this loop, so it runs without runs too.
            tick_health = app.state.tick_health
            app.state.metrics_registry = build_registry(tick_health)
            app.state.tick_task = asyncio.create_task(
                run_tick_loop(
                    interval=settings.run_sync_interval,
                    health=tick_health,
                    log=app.state.turn_log,
                    reconcile=settings.runs_enabled,
                )
            )
            logger.info(
                "Tick loop started, every %ss (runs %s)",
                settings.run_sync_interval,
                "enabled" if settings.runs_enabled else "disabled",
            )

            yield
        except BaseException:
            await _abort_boot(app, heartbeat_task)
            raise

        logger.info("Shutting down PyPSA Web App API")
        if app.state.tick_task is not None:
            app.state.tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app.state.tick_task
        await _stop_liveness(heartbeat_task)
        await app.state.turn_log.aclose()
        if settings.is_local:
            await stop_local_agent(app)
        get_engine().dispose()
        logger.info("Shutdown complete")

    return lifespan
