"""The ASGI application factory.

`create_app` builds a fresh app and installs the Settings it is given, rather
than the module freezing an app at import, so a test can construct the real
wiring (the routers that are actually mounted, the middleware in the order it
really runs) instead of re-assembling an approximation of it.
"""

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.responses import Response

from pypsa_app.backend import boot, spa
from pypsa_app.backend.__version__ import __description__, __version__
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes import (
    admin,
    agent,
    auth,
    auth_oidc,
    charts,
    feedback,
    project_members,
    project_networks,
    projects,
    reports,
    runs,
    statistics,
    tasks,
    version,
)
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.observability.correlation import RequestIdMiddleware
from pypsa_app.backend.observability.health import check_health
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.observability.metrics import render
from pypsa_app.backend.observability.tracking import init_error_tracking
from pypsa_app.backend.ratelimit import build_rate_limiter, rate_limit_default
from pypsa_app.backend.services.agent.turn_log import build_turn_log
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import API_V1_PREFIX, Settings, current, install
from pypsa_app.backend.tasks.serving import LocalPrefect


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
    api.include_router(
        statistics.router, prefix=f"{API_V1_PREFIX}/statistics", tags=["statistics"]
    )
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
    if settings.agent_enabled:
        api.include_router(
            agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"]
        )
    app.include_router(api)


def _add_service_routes(app: FastAPI, settings: Settings) -> None:
    """Health and metrics, which belong to the app rather than a domain."""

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


def create_app(settings: Settings | None = None) -> FastAPI:
    """Assemble the application, installing the given settings if any."""
    if settings is not None:
        install(settings)
    settings = current()
    configure_logging(settings.resolved_log_format)
    init_error_tracking(settings)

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
    # Empty until the lifespan runs, so an app built but never started (a
    # schema-only build, or a route test with its own lifespan) still has one.
    app.state.backend_registry = BackendRegistry()
    app.state.turn_log = build_turn_log(settings)
    app.state.local_prefect = LocalPrefect()

    _add_middleware(app, settings)
    install_exception_handlers(app)
    _include_routers(app, settings)
    _add_service_routes(app, settings)
    # Last: its catch-all route would otherwise swallow everything after it.
    spa.add_spa_routes(app)
    return app
