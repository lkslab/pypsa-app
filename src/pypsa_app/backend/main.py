"""The ASGI application and everything that assembles it.

`create_app` builds a fresh app from a Settings object rather than the module
freezing one at import, so a test can construct the real wiring — the routers
that are actually mounted, the middleware in the order it really runs — instead
of re-assembling an approximation of it.

One honest limit: the route modules read the global settings at their own import
time, most visibly for the rate-limit decorators. Passing a different Settings
here changes what this module assembles, not what those modules already bound.
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from sqlalchemy import select, text
from starlette.responses import Response

from pypsa_app.backend.__version__ import __description__, __version__
from pypsa_app.backend.alembic import run_migrations
from pypsa_app.backend.api.routes import (
    admin,
    agent,
    auth,
    network_ingest,
    networks,
    plots,
    projects,
    public,
    reports,
    runs,
    statistics,
    tasks,
    version,
)
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.auth import session
from pypsa_app.backend.auth.authenticate import (
    ensure_demo_user,
    ensure_system_user,
    resolve_current_user,
)
from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.ratelimit import (
    APIRateLimitMiddleware,
    RateLimitIdentity,
    get_limiter,
    rate_limit_exceeded_handler,
)
from pypsa_app.backend.services.agent_client import AgentServiceError
from pypsa_app.backend.services.agent_resume import heal_orphaned_streaming
from pypsa_app.backend.services.backend_registry import (
    LOCAL_BACKEND_NAME,
    LOCAL_BACKEND_URL,
    backend_registry,
)
from pypsa_app.backend.services.run_reconcile import run_reconcile_loop
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.settings import (
    API_V1_PREFIX,
    SESSION_COOKIE_NAME,
    Settings,
    agent_deps_installed,
)
from pypsa_app.backend.settings import settings as default_settings
from pypsa_app.backend.tasks.serving import start_local_prefect
from pypsa_app.backend.utils.validation import InvalidPathError


class _ContextFormatter(logging.Formatter):
    """Append the extra={...} context to the message.

    Half the app logs context through `extra`, which the stdlib renders only if
    the format string names each key. It named none, so that context was built
    and dropped. Anything not part of a LogRecord is ours.
    """

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        context = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED_LOG_KEYS
        }
        if not context:
            return base
        rendered = " ".join(f"{k}={v!r}" for k, v in sorted(context.items()))
        return f"{base} [{rendered}]"


# Everything logging itself puts on a record; the rest came from extra=.
_RESERVED_LOG_KEYS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName"}


def configure_logging(level: int = logging.INFO) -> None:
    """Install the root handler. Idempotent, so a second call is harmless."""
    handler = logging.StreamHandler()
    handler.setFormatter(
        _ContextFormatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    )
    logging.basicConfig(level=level, handlers=[handler], force=True)


configure_logging()

logger = logging.getLogger(__name__)

# The built frontend, when one has been built into the package.
_SPA_DIR = Path(__file__).parent / "static" / "app"
_SPA_INDEX = _SPA_DIR / "index.html"

_SPA_EXCLUDED_PREFIXES = (
    "api/",
    "docs",
    "redoc",
    "health",
    "openapi.json",
    "assets/",
)


def _sync_backends(settings: Settings) -> None:
    """Upsert backends from settings into the DB and populate the registry."""
    configured = {b.name: b.url for b in settings.resolved_backends}
    db = new_session()
    try:
        for backend in db.scalars(select(SnakedispatchBackend)).all():
            if backend.name in configured:
                backend.url = configured.pop(backend.name)
                backend.is_active = True
            else:
                backend.is_active = False

        for name, url in configured.items():
            db.add(SnakedispatchBackend(name=name, url=url, is_active=True))

        db.commit()

        # Populate registry (needs DB ids for new backends)
        backend_registry.clear()
        for backend in db.scalars(
            select(SnakedispatchBackend).where(SnakedispatchBackend.is_active.is_(True))
        ).all():
            backend_registry.register(backend.id, backend.name, backend.url)

        # Startup health check (non-fatal)
        for bid, client in backend_registry.all_clients().items():
            backend_name = backend_registry.get_name(bid)
            try:
                health = client.health_check()
                logger.info(
                    "Snakedispatch backend %s connected: %s",
                    backend_name,
                    health.get("status"),
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "Snakedispatch backend %s unreachable at startup: %s",
                    backend_name,
                    e,
                )
    finally:
        db.close()


def _sync_local_backend() -> None:
    """Upsert the single local backend row and register its client-less sentinel.

    Local runs execute as a Prefect flow, not through a SnakedispatchClient, so
    the registry entry this seeds carries no client (see backend_registry.py).
    """
    backend_registry.clear()
    db = new_session()
    try:
        local_row = None
        for backend in db.scalars(select(SnakedispatchBackend)).all():
            if backend.name == LOCAL_BACKEND_NAME:
                backend.url = LOCAL_BACKEND_URL
                backend.is_active = True
                local_row = backend
            else:
                backend.is_active = False
        if local_row is None:
            local_row = SnakedispatchBackend(
                name=LOCAL_BACKEND_NAME, url=LOCAL_BACKEND_URL, is_active=True
            )
            db.add(local_row)
        db.commit()
        backend_registry.register(local_row.id, local_row.name, local_row.url)
    finally:
        db.close()


def _prepare_database(settings: Settings) -> None:
    """Migrate, verify the connection, and seed the implicit user if there is one."""
    settings.networks_path.mkdir(parents=True, exist_ok=True)
    run_migrations()

    db = new_session()
    try:
        db.execute(text("SELECT 1"))
        logger.info("Database ready")
        if settings.demo_mode:
            ensure_demo_user(db)
        elif not settings.auth_enabled:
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


def _make_lifespan(
    settings: Settings,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan for an app configured with these settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001 FastAPI lifespan signature
        logger.info(
            "Starting PyPSA Web App API %s against %s",
            __version__,
            settings.database_url,
        )

        _prepare_database(settings)
        _start_auth(settings)

        # Settle turns stranded "streaming" by a crash before this process serves,
        # so the resume sweep does not skip their sessions forever. Unconditional:
        # a chat turn can be orphaned even with no run backend configured.
        healed = heal_orphaned_streaming()
        if healed:
            logger.info("Healed %d orphaned streaming turn(s) to interrupted", healed)

        if settings.is_local and agent_deps_installed():
            # The in-process agent signs its own turn tokens, so mint a secret
            # for this process rather than sharing one across containers.
            settings.agent_service_secret = secrets.token_urlsafe(32)
            logger.info("In-process agent enabled")

        if settings.is_local:
            # Server mode never serves flows from the API process. The worker
            # container does (python -m pypsa_app.worker).
            start_local_prefect()
            if settings.runs_enabled:
                _sync_local_backend()
                logger.info("Local runs enabled, executing as Prefect flows")
            else:
                logger.info("Local mode without runs dependencies; runs disabled")
        elif settings.resolved_backends:
            # Backends must exist in the DB before the registry can map ids.
            _sync_backends(settings)
        else:
            logger.info("No Snakedispatch backends configured")

        # One reconcile loop in both modes: every run executes as a Prefect
        # flow now, local or HPC, so the crash net that catches a flow that
        # never got to report its own terminal status applies either way.
        reconcile_task = None
        if settings.runs_enabled:
            reconcile_task = asyncio.create_task(
                run_reconcile_loop(interval=settings.run_sync_interval)
            )
            logger.info(
                "Run reconcile loop started, every %ss", settings.run_sync_interval
            )

        yield

        logger.info("Shutting down PyPSA Web App API")
        if reconcile_task is not None:
            reconcile_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reconcile_task
        get_engine().dispose()
        logger.info("Shutdown complete")

    return lifespan


def _add_middleware(app: FastAPI, settings: Settings) -> None:
    """Middleware, outermost first. Order is behaviour, so it lives in one place."""
    app.state.limiter = get_limiter()
    app.add_middleware(APIRateLimitMiddleware)

    @app.middleware("http")
    async def _attach_user_for_ratelimit(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Resolve identity once per request so the rate-limit key_func sees it."""
        request.state.user = None
        if not settings.auth_enabled or request.method == "OPTIONS":
            return await call_next(request)
        has_session = SESSION_COOKIE_NAME in request.cookies
        auth_header = request.headers.get("authorization", "")
        has_bearer = auth_header.lower().startswith("bearer ")
        if not has_session and not has_bearer:
            return await call_next(request)
        try:
            db = new_session()
            try:
                user = resolve_current_user(request, db)
                if user is not None:
                    request.state.user = RateLimitIdentity(
                        id=user.id, username=user.username
                    )
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            # Route's auth dependency handles the status code
            logger.warning("ratelimit user resolution failed", exc_info=True)
        return await call_next(request)

    if settings.demo_mode:
        _add_demo_readonly_middleware(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# Writes the demo deployment refuses. Kept as paths rather than a permission,
# because it is a property of the deployment and not of the caller.
_DEMO_POST_ALLOWLIST = frozenset(
    {
        f"{API_V1_PREFIX}/auth/login",
        f"{API_V1_PREFIX}/auth/logout",
        f"{API_V1_PREFIX}/plots/generate",
        f"{API_V1_PREFIX}/plots/explore",
        f"{API_V1_PREFIX}/statistics/",
        f"{API_V1_PREFIX}/statistics",
        f"{API_V1_PREFIX}/statistics/batch",
    }
)


def _add_demo_readonly_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def _demo_readonly(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and request.url.path not in _DEMO_POST_ALLOWLIST
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "Demo deployment is read-only"},
            )
        return await call_next(request)


def _add_exception_handlers(app: FastAPI) -> None:
    # slowapi narrows exc to RateLimitExceeded, which Starlette's signature rejects
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]

    @app.exception_handler(SnakedispatchError)
    async def snakedispatch_exception_handler(
        request: Request,  # noqa: ARG001 FastAPI exception handler signature
        exc: SnakedispatchError,
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(AgentServiceError)
    async def agent_service_exception_handler(
        request: Request,  # noqa: ARG001 FastAPI exception handler signature
        exc: AgentServiceError,
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(InvalidPathError)
    async def invalid_path_handler(
        request: Request,  # noqa: ARG001 FastAPI exception handler signature
        exc: InvalidPathError,
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(Exception)
    async def global_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        if isinstance(exc, HTTPException):
            raise exc

        logger.error(
            "Unexpected %s handling %s %s",
            exc.__class__.__name__,
            request.method,
            request.url.path,
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred"},
        )


def _include_routers(app: FastAPI, settings: Settings) -> None:
    """Mount the routers this deployment offers."""
    if settings.auth_enabled:
        app.include_router(auth.router, prefix=f"{API_V1_PREFIX}/auth", tags=["auth"])
    # Public share links must not depend on auth being enabled.
    app.include_router(public.router, prefix=f"{API_V1_PREFIX}/public", tags=["public"])
    app.include_router(admin.router, prefix=f"{API_V1_PREFIX}/admin", tags=["admin"])
    app.include_router(
        networks.router, prefix=f"{API_V1_PREFIX}/networks", tags=["networks"]
    )
    if not settings.demo_mode:
        app.include_router(
            network_ingest.router,
            prefix=f"{API_V1_PREFIX}/networks",
            tags=["networks"],
        )
    app.include_router(
        projects.router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
    )
    app.include_router(
        reports.router, prefix=f"{API_V1_PREFIX}/reports", tags=["reports"]
    )
    app.include_router(plots.router, prefix=f"{API_V1_PREFIX}/plots", tags=["plots"])
    app.include_router(
        statistics.router,
        prefix=f"{API_V1_PREFIX}/statistics",
        tags=["statistics"],
    )
    app.include_router(
        version.router, prefix=f"{API_V1_PREFIX}/version", tags=["version"]
    )
    app.include_router(tasks.router, prefix=f"{API_V1_PREFIX}/tasks", tags=["tasks"])
    # Scoped to the current user, so it serves both server (per-user) and local.
    app.include_router(
        settings_routes.router,
        prefix=f"{API_V1_PREFIX}/settings",
        tags=["settings"],
    )
    if settings.runs_enabled:
        app.include_router(runs.router, prefix=f"{API_V1_PREFIX}/runs", tags=["runs"])
    # Local mounts whenever the deps are present and gates each turn on the
    # per-request capability. Server gates the whole router on its env config.
    agent_mounted = (
        agent_deps_installed() if settings.is_local else settings.agent_enabled
    )
    if agent_mounted:
        app.include_router(
            agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"]
        )


def _add_service_routes(app: FastAPI, settings: Settings) -> None:
    """Health and the API root, which belong to the app rather than a domain."""

    @app.get("/health")
    def health_check() -> dict[str, Any]:
        if settings.is_local:
            # No Redis to reach, so the cache is in-memory and always healthy.
            return {
                "status": "healthy",
                "version": __version__,
                "mode": "local",
                "cache": {"status": "healthy", "type": "memory"},
            }
        # ping answers False rather than raising, so there is nothing to catch.
        cache_healthy = get_cache_service().ping()
        return {
            "status": "healthy" if cache_healthy else "degraded",
            "version": __version__,
            "mode": "server",
            "cache": {
                "status": "healthy" if cache_healthy else "unhealthy",
                "type": "redis",
            },
        }

    @app.get("/")
    def root() -> Response:
        if _SPA_INDEX.exists():
            return FileResponse(_SPA_INDEX)
        return JSONResponse(
            {
                "message": "PyPSA Web App API",
                "version": __version__,
                "docs": "/docs",
            }
        )


def _add_spa_routes(app: FastAPI) -> None:
    """Serve the built frontend, if one was built into the package.

    Checked once here rather than per request: the mount has to exist before the
    first request, and a container that starts with no build needs a restart
    after one appears. Rebuilding over an existing build is picked up live,
    since StaticFiles reads from disk each time.
    """
    if not _SPA_INDEX.exists():
        return

    app.mount("/assets", StaticFiles(directory=_SPA_DIR / "assets"), name="spa-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_catch_all(full_path: str) -> Response:
        """SPA fallback: client-side routes get index.html, real files get served."""
        if full_path.startswith(_SPA_EXCLUDED_PREFIXES):
            raise HTTPException(status_code=404)
        candidate = (_SPA_DIR / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(_SPA_DIR.resolve()):
            return FileResponse(candidate)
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

    _add_middleware(app, settings)
    _add_exception_handlers(app)
    _include_routers(app, settings)
    _add_service_routes(app, settings)
    # Last: its catch-all route would otherwise swallow everything after it.
    _add_spa_routes(app)
    return app


app = create_app()
