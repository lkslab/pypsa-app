"""Deep health checks, one verdict per dependency, computed at request time.

Nothing here is in-process state. A server-mode run finishes in the worker
process, so the only honest way to know whether the worker is alive is to
ask Prefect, not to count something the API process itself tracked.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal, TypedDict

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterName
from sqlalchemy import text

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.database import new_session
from pypsa_app.backend.settings import Settings
from pypsa_app.backend.tasks.serving import RUN_DEPLOYMENT_NAME, LocalPrefect

logger = logging.getLogger(__name__)

CheckStatus = Literal["healthy", "unhealthy", "skipped"]

WORKER_STALE_AFTER = timedelta(seconds=60)

_SKIPPED: "Check" = {"status": "skipped", "detail": ""}


class Check(TypedDict):
    status: CheckStatus
    detail: str  # "" when healthy, unless the detail is the point (e.g. cache type)


class HealthReport(TypedDict):
    status: Literal["healthy", "degraded", "unhealthy"]
    version: str
    mode: Literal["local", "server"]
    checks: dict[str, Check]


def _healthy(detail: str = "") -> Check:
    return {"status": "healthy", "detail": detail}


def _unhealthy(detail: str) -> Check:
    return {"status": "unhealthy", "detail": detail}


def _check_database_sync() -> Check:
    try:
        with new_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 -- reported in the check, not re-raised
        return _unhealthy(str(exc))
    return _healthy()


async def _check_database() -> Check:
    return await asyncio.to_thread(_check_database_sync)


def _check_cache(settings: Settings) -> Check:
    if settings.is_local:
        return _healthy("memory")
    return _healthy("redis") if get_cache_service().ping() else _unhealthy("redis")


async def _check_prefect(settings: Settings) -> Check:
    if settings.is_local or not settings.runs_enabled:
        return _SKIPPED
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{settings.prefect_api_url}/health", timeout=3.0
            )
    except httpx.HTTPError as exc:
        return _unhealthy(str(exc))
    if response.is_success:
        return _healthy()
    return _unhealthy(f"HTTP {response.status_code}")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _age_detail(age: timedelta) -> str:
    return f"last polled {int(age.total_seconds())}s ago"


async def _check_worker_deployments(settings: Settings) -> Check:
    """The server-mode worker check, at least one fresh `last_polled`."""
    if not settings.runs_enabled:
        return _SKIPPED
    try:
        async with get_client() as client:
            deployments = await asyncio.wait_for(
                client.read_deployments(
                    deployment_filter=DeploymentFilter(
                        name=DeploymentFilterName(any_=[RUN_DEPLOYMENT_NAME])
                    )
                ),
                timeout=3.0,
            )
    except Exception as exc:
        logger.debug("Worker health probe failed", exc_info=True)
        return _unhealthy(str(exc))

    ages = [
        datetime.now(UTC) - _as_utc(d.last_polled)
        for d in deployments
        if d.last_polled is not None
    ]
    if not ages:
        return _unhealthy("no worker deployment found")

    freshest = min(ages)
    detail = _age_detail(freshest)
    return _healthy(detail) if freshest <= WORKER_STALE_AFTER else _unhealthy(detail)


async def _check_worker(
    settings: Settings, local_prefect: LocalPrefect | None
) -> Check:
    if settings.is_local:
        serving = local_prefect is not None and local_prefect.is_serving
        return _healthy() if serving else _unhealthy("serve threads not running")
    return await _check_worker_deployments(settings)


async def check_health(
    settings: Settings, *, local_prefect: LocalPrefect | None
) -> HealthReport:
    """The report `/health` publishes, one status per dependency plus an overall status.

    `unhealthy` when the database is down, `degraded` when only some other
    check failed, `healthy` otherwise. `checks` never disagrees with `status`
    about whether the app can serve requests.
    """
    checks: dict[str, Check] = {
        "database": await _check_database(),
        "cache": _check_cache(settings),
        "prefect": await _check_prefect(settings),
        "worker": await _check_worker(settings, local_prefect),
    }

    if checks["database"]["status"] == "unhealthy":
        status: Literal["healthy", "degraded", "unhealthy"] = "unhealthy"
    elif any(check["status"] == "unhealthy" for check in checks.values()):
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "version": __version__,
        "mode": settings.mode,
        "checks": checks,
    }
