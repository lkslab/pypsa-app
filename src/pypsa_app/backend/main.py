"""The ASGI application and everything that assembles it.

`create_app` builds a fresh app from a Settings object rather than the module
freezing one at import, so a test can construct the real wiring — the routers
that are actually mounted, the middleware in the order it really runs — instead
of re-assembling an approximation of it.
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.responses import Response

from pypsa_app.backend.__version__ import __description__, __version__
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes import (
    admin,
    agent,
    auth,
    auth_oidc,
    feedback,
    network_ingest,
    networks,
    plots,
    project_members,
    projects,
    reports,
    runs,
    tasks,
    version,
)
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.auth import session
from pypsa_app.backend.auth.authenticate import ensure_system_user
from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.migrations import run_migrations, verify_schema
from pypsa_app.backend.observability.correlation import RequestIdMiddleware
from pypsa_app.backend.observability.health import check_health
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.observability.metrics import build_registry, render
from pypsa_app.backend.observability.tracking import init_error_tracking
from pypsa_app.backend.ratelimit import build_rate_limiter, rate_limit_default
from pypsa_app.backend.services.agent.monitors import heal_half_claimed_monitors
from pypsa_app.backend.services.agent.status import heal_orphaned_streaming
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.report_runs import (
    ReportRunRegistry,
    mark_orphaned_report_runs,
)
from pypsa_app.backend.services.runs.backend_registry import (
    BackendRegistry,
    sync_backends,
)
from pypsa_app.backend.services.runs.backends_file import (
    BackendsFileError,
    BackendSpec,
    LocalBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.limits import ensure_run_limits
from pypsa_app.backend.services.runs.spawners import verify_agent_runtime
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.backend.settings import settings as default_settings
from pypsa_app.backend.tasks.serving import LocalPrefect
from pypsa_app.backend.tasks.tick import TickHealth, run_tick_loop

configure_logging(default_settings.resolved_log_format)

logger = logging.getLogger(__name__)

# The built frontend, when one has been built into the package.
_SPA_DIR = Path(__file__).parent / "static" / "app"
_SPA_INDEX = _SPA_DIR / "index.html"

_BUILD_COMMAND = "cd frontend/app && npm install && npm run build"


def _missing_build_response() -> HTMLResponse:
    """What a source checkout that never built the frontend gets instead of the app.

    Installs from a wheel ship the build as package data, so this only ever
    fires for developers.
    """
    return HTMLResponse(
        "<!doctype html>\n"
        "<html><head><title>PyPSA App - frontend not built</title></head>\n"
        "<body>\n"
        f"<h1>PyPSA Web App API {__version__}</h1>\n"
        "<p>The frontend has not been built in this checkout. Build it once:</p>\n"
        f"<pre><code>{_BUILD_COMMAND}</code></pre>\n"
        "<p>then refresh this page. The API is up: "
        '<a href="/docs">/docs</a>.</p>\n'
        "</body></html>\n",
        status_code=503,
    )


_SPA_EXCLUDED_PREFIXES = (
    "api/",
    "docs",
    "redoc",
    "health",
    "metrics",
    "openapi.json",
    "assets/",
)


def _prepare_database(settings: Settings) -> None:
    """Migrate, verify the connection, and seed the implicit user if there is one."""
    settings.networks_path.mkdir(parents=True, exist_ok=True)
    run_migrations()
    # Refuse to serve against a schema this build does not describe, before
    # Prefect, the reconcile loop, or auth start.
    verify_schema(get_engine())

    db = new_session()
    try:
        db.execute(text("SELECT 1"))
        logger.info("Database ready")
        if not settings.auth_enabled:
            ensure_system_user(db)
    finally:
        db.close()


def _start_auth(settings: Settings) -> None:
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

    # Connect now rather than on the first authenticated request, so a bad
    # Redis configuration fails at startup.
    session.get_session_store()


async def _sync_backend_registry(app: FastAPI, settings: Settings) -> None:
    """Sync configured backends into the DB and load the live ones into the registry.

    Local mode registers its sentinel ahead of the file-configured backends.
    Server mode registers the same sentinel ahead of the file's entries
    whenever a run runtime is configured (`run_runtime != "disabled"`, the
    worker then executing those runs directly on its own host, no separate
    service needed), and the file's entries alone otherwise. A
    `BackendsFileError` (a malformed backends file, or an explicitly
    configured one that does not exist) propagates and fails boot, the same
    treatment a bad setting gets elsewhere. A server deployment with an
    empty file and no run runtime still syncs, so stale rows deactivate
    instead of lingering active. Turning the run runtime off retires the
    sentinel row the same way.
    """
    if settings.backends_file and not settings.backends_file_path.exists():
        msg = f"BACKENDS_FILE={settings.backends_file} does not exist"
        raise BackendsFileError(msg)
    file_specs = load_backends_file(settings.backends_file_path)

    specs: Sequence[BackendSpec] = file_specs
    if settings.is_local:
        # Server mode never serves flows from the API process. The worker
        # container does (python -m pypsa_app.worker).
        app.state.local_prefect.start()
        specs = [LocalBackendSpec(), *file_specs]
        logger.info("Local runs enabled, executing as Prefect flows")
    elif settings.run_runtime != "disabled":
        specs = [LocalBackendSpec(), *file_specs]
        logger.info("Server-mode local runs enabled, executing on the worker's host")
    if not specs:
        logger.info("No compute backends configured")

    # Backends must exist in the DB before the registry can map ids.
    db = new_session()
    try:
        app.state.backend_registry.load(sync_backends(db, specs))
    finally:
        db.close()


def _make_lifespan(
    settings: Settings,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan for an app configured with these settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting PyPSA Web App API %s against %s",
            __version__,
            settings.database_url,
        )

        if not _SPA_INDEX.exists():
            logger.warning(
                "No built frontend found, / will answer 503 until one exists. "
                "Build it with: %s",
                _BUILD_COMMAND,
            )

        _prepare_database(settings)
        _start_auth(settings)

        # A limiter that cannot count is a limiter that does not limit, so a
        # misconfigured storage refuses to serve rather than serving unlimited.
        if app.state.rate_limiter is not None and not (
            await app.state.rate_limiter.storage.check()
        ):
            msg = f"Rate limit storage unreachable at {settings.redis_url}"
            raise RuntimeError(msg)

        # Settle turns stranded "streaming" by a crash before this process serves,
        # so the resume sweep does not skip their sessions forever, and release
        # monitors a crash left claimed but undelivered. Unconditional: a chat
        # turn can be orphaned even with no run backend configured.
        healed = heal_orphaned_streaming()
        if healed:
            logger.info("Healed %d orphaned streaming turn(s) to interrupted", healed)
        released = heal_half_claimed_monitors()
        if released:
            logger.info("Released %d half-claimed monitor(s)", released)

        healed_reports = mark_orphaned_report_runs()
        if healed_reports:
            logger.info("Healed %d orphaned report run(s) to error", healed_reports)

        if settings.is_local:
            # The in-process agent signs its own turn tokens, so mint a secret
            # for this process rather than sharing one across containers.
            settings.agent_service_secret = secrets.token_urlsafe(32)
            logger.info("In-process agent enabled")

        await _sync_backend_registry(app, settings)

        # acquire_run_slots' strict=True only enforces the limit once it
        # exists, so an unreachable Prefect API must fail boot here instead of
        # letting every microvm run through uncounted.
        if not settings.is_local and settings.runs_enabled:
            try:
                await ensure_run_limits(slots=settings.run_vm_slots)
            except Exception as exc:
                msg = (
                    "Prefect API unreachable, cannot create the run VM "
                    "concurrency limits"
                )
                raise RuntimeError(msg) from exc

        # Refuses to boot on a mismatch between this process's own runtime
        # setting and what the agent service itself reports (an unreachable
        # agent only warns; see services/runs/spawners.py), the same RuntimeError
        # idiom the rate-limit storage check above already uses.
        await verify_agent_runtime(settings)

        # One tick loop in both modes, always started. Assistant monitors
        # (a workflow clone, not only a run) settle through it, so a
        # deployment without compute backends still needs it. Only the run
        # reconcile phase depends on runs being enabled.
        tick_health = TickHealth()
        app.state.tick_health = tick_health
        app.state.metrics_registry = build_registry(tick_health)
        app.state.tick_task = asyncio.create_task(
            run_tick_loop(
                interval=settings.run_sync_interval,
                health=tick_health,
                turns=app.state.turns,
                reconcile=settings.runs_enabled,
            )
        )
        logger.info(
            "Tick loop started, every %ss (runs %s)",
            settings.run_sync_interval,
            "enabled" if settings.runs_enabled else "disabled",
        )

        yield

        logger.info("Shutting down PyPSA Web App API")
        if app.state.tick_task is not None:
            app.state.tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app.state.tick_task
        get_engine().dispose()
        logger.info("Shutdown complete")

    return lifespan


def _add_middleware(app: FastAPI, settings: Settings) -> None:
    """Middleware, outermost last, since Starlette runs the last one added first."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Outermost, so every response carries a request id, even one CORS refuses.
    app.add_middleware(RequestIdMiddleware)


def _include_routers(app: FastAPI, settings: Settings) -> None:
    """Mount the routers this deployment offers.

    Everything hangs off one parent router carrying the default rate-limit
    tier, so no API route can be mounted without it. /health and the SPA stay
    outside and unlimited.
    """
    api = APIRouter(dependencies=[Depends(rate_limit_default)])
    if settings.auth_enabled:
        api.include_router(auth.router, prefix=f"{API_V1_PREFIX}/auth", tags=["auth"])
        # Local mode stores no feedback, so this router is server mode only.
        api.include_router(feedback.router, prefix=API_V1_PREFIX, tags=["feedback"])
        if settings.oidc_enabled:
            api.include_router(
                auth_oidc.router,
                prefix=f"{API_V1_PREFIX}/auth/oidc",
                tags=["auth"],
            )
        # Local mode has no admin surface, the synthetic system user is the
        # only account and it is already an admin.
        api.include_router(
            admin.router, prefix=f"{API_V1_PREFIX}/admin", tags=["admin"]
        )
    # Before the main networks router, so /register is never read as a network id.
    if settings.is_local:
        api.include_router(
            networks.local_router, prefix=f"{API_V1_PREFIX}/networks", tags=["networks"]
        )
    api.include_router(
        networks.router, prefix=f"{API_V1_PREFIX}/networks", tags=["networks"]
    )
    api.include_router(
        network_ingest.router,
        prefix=f"{API_V1_PREFIX}/networks",
        tags=["networks"],
    )
    # Before the main projects router, whose /{project_id} would otherwise claim
    # /browse and answer a bad-UUID error.
    if settings.is_local:
        api.include_router(
            projects.local_router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
        )
    api.include_router(
        projects.router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
    )
    api.include_router(
        project_members.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(
        reports.router, prefix=f"{API_V1_PREFIX}/reports", tags=["reports"]
    )
    api.include_router(plots.router, prefix=f"{API_V1_PREFIX}/plots", tags=["plots"])
    api.include_router(
        version.router, prefix=f"{API_V1_PREFIX}/version", tags=["version"]
    )
    api.include_router(tasks.router, prefix=f"{API_V1_PREFIX}/tasks", tags=["tasks"])
    # Instance-wide, admin-gated (SYSTEM_MANAGE). Local mode reaches it through
    # its synthetic admin, so it always mounts rather than gating on mode.
    api.include_router(
        settings_routes.router,
        prefix=f"{API_V1_PREFIX}/settings",
        tags=["settings"],
    )
    if settings.runs_enabled:
        api.include_router(runs.router, prefix=f"{API_V1_PREFIX}/runs", tags=["runs"])
    # Local always mounts and gates each turn on the per-request capability.
    # Server gates the whole router on its env config.
    agent_mounted = settings.is_local or settings.agent_enabled
    if agent_mounted:
        api.include_router(
            agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"]
        )
    app.include_router(api)


def _add_service_routes(app: FastAPI, settings: Settings) -> None:
    """Health and the API root, which belong to the app rather than a domain."""

    @app.get("/health")
    async def health_check(request: Request) -> Response:
        report = await check_health(
            settings,
            local_prefect=request.app.state.local_prefect,
        )
        status_code = 503 if report["status"] == "unhealthy" else 200
        return JSONResponse(report, status_code=status_code)

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request) -> Response:
        payload, content_type = render(request.app.state.metrics_registry)
        return Response(content=payload, media_type=content_type)

    @app.get("/")
    def root() -> Response:
        if _SPA_INDEX.exists():
            return FileResponse(_SPA_INDEX)
        return _missing_build_response()


def _add_spa_routes(app: FastAPI) -> None:
    """Serve the built frontend.

    Existence is checked per request rather than at startup, and StaticFiles
    reads from disk each time, so a build appearing mid-run and a rebuild over
    an existing one are both served without a restart.
    """
    app.mount(
        "/assets",
        StaticFiles(directory=_SPA_DIR / "assets", check_dir=False),
        name="spa-assets",
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_catch_all(full_path: str) -> Response:
        """SPA fallback: client-side routes get index.html, real files get served."""
        if full_path.startswith(_SPA_EXCLUDED_PREFIXES):
            raise HTTPException(status_code=404)
        candidate = (_SPA_DIR / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(_SPA_DIR.resolve()):
            return FileResponse(candidate)
        if not _SPA_INDEX.exists():
            return _missing_build_response()
        return FileResponse(_SPA_INDEX)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Assemble the application. Defaults to the process-wide settings."""
    settings = settings if settings is not None else default_settings

    app = FastAPI(
        title="PyPSA App",
        version=__version__,
        description=__description__,
        openapi_url=f"{API_V1_PREFIX}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_make_lifespan(settings),
    )

    app.state.rate_limiter = (
        build_rate_limiter(settings) if settings.ratelimit_active else None
    )
    # Empty until the lifespan runs, so an app built but never started (a
    # schema-only build, or a route test with its own lifespan) still has one.
    app.state.backend_registry = BackendRegistry()
    app.state.turns = TurnRegistry()
    app.state.report_runs = ReportRunRegistry()
    app.state.local_prefect = LocalPrefect()

    init_error_tracking(settings)
    _add_middleware(app, settings)
    install_exception_handlers(app)
    _include_routers(app, settings)
    _add_service_routes(app, settings)
    # Last: its catch-all route would otherwise swallow everything after it.
    _add_spa_routes(app)
    return app


app = create_app()
