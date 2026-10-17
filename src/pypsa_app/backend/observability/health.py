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
from pypsa_app.backend.services.agent.endpoint import agent_client
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.runs.exec_host import probe_exec_host
from pypsa_app.backend.settings import Settings
from pypsa_app.backend.tasks.dispatch import RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.serving import LocalPrefect

logger = logging.getLogger(__name__)

# "unconfined" is informational, not a failure: `unsafe-process` is a
# deliberate, honestly-reported deployment choice (see `exec_runtime`'s
# own description), so it never degrades the aggregate `status` the way
# `unhealthy` does.
CheckStatus = Literal["healthy", "unhealthy", "skipped", "unconfined"]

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


def _unconfined(detail: str) -> Check:
    return {"status": "unconfined", "detail": detail}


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
    if not settings.redis_enabled:
        return _healthy("memory")
    return _healthy("redis") if get_cache_service().ping() else _unhealthy("redis")


async def _check_prefect(settings: Settings) -> Check:
    if settings.prefect_embedded or not settings.runs_enabled:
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
    if settings.prefect_embedded:
        serving = local_prefect is not None and local_prefect.is_serving
        return _healthy() if serving else _unhealthy("serve threads not running")
    return await _check_worker_deployments(settings)


async def _check_agent(settings: Settings) -> Check:
    """The assistant service: skipped on a server without it configured,
    healthy once `/health` answers `{"status": "ok"}`. Its runtime is the exec
    host's business, checked by `_check_exec_host`."""
    if not settings.agent_enabled:
        return _SKIPPED

    try:
        async with agent_client(httpx.Timeout(3.0)) as client:
            response = await client.get("/health")
    except (httpx.HTTPError, AgentServiceError):
        return _unhealthy("agent service unreachable")
    if not response.is_success:
        return _unhealthy("agent service unreachable")
    try:
        ok = response.json().get("status") == "ok"
    except (ValueError, AttributeError):
        ok = False
    if not ok:
        return _unhealthy("agent service health payload is not understood")
    return _healthy()


def _exec_runtime_check(runtime: str, image_digest: str | None) -> Check:
    """The reported-runtime half of `_check_exec_host`."""
    if runtime == "unsafe-process":
        return _unconfined("unsafe-process")
    if runtime == "microvm":
        if image_digest is None:
            return _unhealthy("microvm runtime reports no image digest")
        return _healthy(f"microvm {image_digest}")
    return _healthy("disabled")


async def _check_exec_host(settings: Settings) -> Check:
    """The exec host that runs jobs and tool calls.

    Skipped on a server with runs and the assistant both off. Local mode runs
    in process, so it reports `unsafe-process` without a probe. Otherwise the
    host is probed: `unhealthy` when unreachable or when its runtime disagrees
    with `EXEC_RUNTIME`, `unconfined` (informational, an honestly reported
    unsafe runtime) for `unsafe-process`, healthy with the image digest for
    `microvm`. `detail` of a microvm report starts with
    `microvm `, the integration suite's own signal for the confined shape.
    """
    if not (settings.exec_active or settings.agent_enabled):
        return _SKIPPED
    if not settings.exec_host_url:
        # Local mode: no exec host process, jobs run in this one, unconfined.
        return _healthy("unsafe-process")

    probe = await probe_exec_host(settings)
    if not probe.reachable:
        return _unhealthy("exec host unreachable")
    if probe.health is None:
        return _unhealthy("exec host health payload is not understood")
    expected = settings.resolved_exec_runtime
    reported = probe.health.runtime
    if reported != expected:
        return _unhealthy(
            f"exec host reports runtime {reported}, EXEC_RUNTIME={expected}"
        )
    return _exec_runtime_check(reported, probe.health.image_digest)


async def check_health(
    settings: Settings,
    *,
    local_prefect: LocalPrefect | None,
) -> HealthReport:
    """The report `/health` publishes, one status per dependency plus an overall status.

    `unhealthy` when the database is down, `degraded` when only some other
    check failed, `healthy` otherwise. `unconfined` is informational (an
    honestly reported unsafe runtime, not a failure) and never degrades the
    aggregate. `checks` never disagrees with `status` about whether the app
    can serve requests.
    """
    database_check = await _check_database()
    cache_check = _check_cache(settings)
    # Each of these carries its own ~3s outbound budget; run them concurrently
    # so an unreachable agent and a hanging prefect API don't sum past the
    # compose healthcheck's own 5s client timeout.
    (
        prefect_check,
        worker_check,
        agent_check,
        exec_host_check,
    ) = await asyncio.gather(
        _check_prefect(settings),
        _check_worker(settings, local_prefect),
        _check_agent(settings),
        _check_exec_host(settings),
    )
    checks: dict[str, Check] = {
        "database": database_check,
        "cache": cache_check,
        "prefect": prefect_check,
        "worker": worker_check,
        "agent": agent_check,
        "exec_host": exec_host_check,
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
