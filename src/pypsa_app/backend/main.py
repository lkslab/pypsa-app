"""The ASGI application factory.

`create_app` builds a fresh app per call, so tests construct the real wiring.
"""

from collections.abc import Callable

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.responses import Response

from pypsa_app.backend import boot, spa
from pypsa_app.backend.__version__ import __description__, __version__
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.no_store import NoStoreMiddleware
from pypsa_app.backend.api.ratelimit import build_rate_limiter, rate_limit_default
from pypsa_app.backend.api.routes import (
    admin,
    agent,
    auth,
    auth_oidc,
    boards,
    charts,
    feedback,
    models,
    project_members,
    project_networks,
    projects,
    reports,
    runs,
    store,
    version,
)
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.correlation import RequestIdMiddleware
from pypsa_app.backend.observability.health import check_health
from pypsa_app.backend.services.agent.session_log import build_session_log
from pypsa_app.backend.settings import API_V1_PREFIX, Settings, current, install


def _add_middleware(app: FastAPI, settings: Settings) -> None:
    """Middleware, outermost last, since Starlette runs the last one added first."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(NoStoreMiddleware)
    # Outermost, so every response carries a request id, even one CORS refuses.
    app.add_middleware(RequestIdMiddleware)


def _include_routers(app: FastAPI, settings: Settings) -> None:
    """Mount the routers this deployment offers.

    Everything hangs off one parent router carrying the default rate limit.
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
    # Before the main projects router, whose /{project_id} would otherwise claim
    # /browse and answer a bad-UUID error.
    if settings.is_local:
        api.include_router(
            projects.local_router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
        )
    api.include_router(
        boards.router, prefix=f"{API_V1_PREFIX}/projects", tags=["boards"]
    )
    api.include_router(
        projects.router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
    )
    api.include_router(
        project_networks.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(
        project_members.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(
        reports.router, prefix=f"{API_V1_PREFIX}/reports", tags=["reports"]
    )
    api.include_router(charts.router, prefix=API_V1_PREFIX, tags=["charts"])
    api.include_router(models.router, prefix=f"{API_V1_PREFIX}/models", tags=["models"])
    api.include_router(
        version.router, prefix=f"{API_V1_PREFIX}/version", tags=["version"]
    )
    # Instance-wide, admin-gated (SYSTEM_MANAGE). Local mode reaches it through
    # its synthetic admin, so it always mounts rather than gating on mode.
    api.include_router(
        settings_routes.router,
        prefix=f"{API_V1_PREFIX}/settings",
        tags=["settings"],
    )
    if settings.runs_enabled:
        api.include_router(runs.router, prefix=f"{API_V1_PREFIX}/runs", tags=["runs"])
    if settings.store_bucket_enabled:
        api.include_router(
            store.router, prefix=f"{API_V1_PREFIX}/store", tags=["store"]
        )
    # Each turn gates on the per-request capability.
    api.include_router(agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"])
    app.include_router(api)


def _add_service_routes(app: FastAPI, settings: Settings) -> None:
    """Health, which belongs to the app rather than a domain."""

    @app.get("/health")
    async def health_check(request: Request) -> Response:
        report = await check_health(
            request.app.state.health_probes,
            version=__version__,
            mode=settings.mode,
        )
        status_code = 503 if report["status"] == "unhealthy" else 200
        return JSONResponse(report, status_code=status_code)


def create_app(
    settings: Settings | None = None,
    *,
    worker_factory: Callable[..., object] | None = None,
) -> FastAPI:
    """Assemble the application, installing the given settings if any.

    ``worker_factory`` builds the local in-process worker, `Worker` when None.
    """
    if settings is not None:
        install(settings)
    settings = current()
    bootstrap(settings)

    app = FastAPI(
        title="PyPSA App",
        version=__version__,
        description=__description__,
        openapi_url=f"{API_V1_PREFIX}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=boot.make_lifespan(),
    )

    app.state.rate_limiter = (
        build_rate_limiter(settings) if settings.ratelimit_active else None
    )
    app.state.session_log = build_session_log(settings)
    # The lifespan builds and starts the worker, local mode only.
    app.state.worker_factory = worker_factory
    app.state.worker = None
    app.state.worker_task = None
    app.state.job_nudge = None
    boot.install_health_probes(app)

    _add_middleware(app, settings)
    install_exception_handlers(app)
    _include_routers(app, settings)
    _add_service_routes(app, settings)
    # Last: its catch-all route would otherwise swallow everything after it.
    spa.add_spa_routes(app)
    return app
