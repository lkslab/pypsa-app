"""Deep health checks, one verdict per dependency, computed at request time.

Nothing here is in-process state. A server-mode run finishes in the worker
process, so the only honest way to know whether the worker is alive is to
ask Prefect, not to count something the API process itself tracked.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, TypedDict

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterName
from sqlalchemy import text

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.database import new_session
from pypsa_app.backend.services.runs.spawners import probe_agent
from pypsa_app.backend.settings import Settings
from pypsa_app.backend.tasks.dispatch import RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.serving import WORKER_STALE_AFTER, LocalPrefect

logger = logging.getLogger(__name__)

# "unconfined" is informational, not a failure: `unsafe-process` is a
# deliberate, honestly-reported deployment choice (see `agent_exec_runtime`'s
# own description), so it never degrades the aggregate `status` the way
# `unhealthy` does.
CheckStatus = Literal["healthy", "unhealthy", "skipped", "unconfined"]

PROBE_TIMEOUT = 3.0

SKIPPED: "Check" = {"status": "skipped", "detail": ""}


class Check(TypedDict):
    status: CheckStatus
    detail: str  # "" when healthy, unless the detail is the point (e.g. cache type)


class HealthReport(TypedDict):
    status: Literal["healthy", "degraded", "unhealthy"]
    version: str
    mode: Literal["local", "server"]
    checks: dict[str, Check]


class Probe(Protocol):
    """One dependency's health check, named for its key in the report.

    `check` never raises for a dependency failure, it returns a `Check`.
    """

    name: str

    async def check(self) -> Check: ...


class SkippedProbe:
    """A probe slot the deployment shape does not use, so the report keeps its key."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def check(self) -> Check:
        return SKIPPED


def healthy(detail: str = "") -> Check:
    return {"status": "healthy", "detail": detail}


def unhealthy(detail: str) -> Check:
    return {"status": "unhealthy", "detail": detail}


def unconfined(detail: str) -> Check:
    return {"status": "unconfined", "detail": detail}


def _check_database_sync() -> Check:
    try:
        with new_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 -- reported in the check, not re-raised
        return unhealthy(str(exc))
    return healthy()


async def _check_database() -> Check:
    return await asyncio.to_thread(_check_database_sync)


def _check_cache(settings: Settings) -> Check:
    if not settings.redis_enabled:
        return healthy("memory")
    return healthy("redis") if get_cache_service().ping() else unhealthy("redis")


async def _check_prefect(settings: Settings) -> Check:
    if settings.prefect_embedded or not settings.runs_enabled:
        return SKIPPED
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{settings.prefect_api_url}/health", timeout=3.0
            )
    except httpx.HTTPError as exc:
        return unhealthy(str(exc))
    if response.is_success:
        return healthy()
    return unhealthy(f"HTTP {response.status_code}")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _age_detail(age: timedelta) -> str:
    return f"last polled {int(age.total_seconds())}s ago"


async def _check_worker_deployments(settings: Settings) -> Check:
    """The server-mode worker check, at least one fresh `last_polled`."""
    if not settings.runs_enabled:
        return SKIPPED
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
        return unhealthy(str(exc))

    ages = [
        datetime.now(UTC) - _as_utc(d.last_polled)
        for d in deployments
        if d.last_polled is not None
    ]
    if not ages:
        return unhealthy("no worker deployment found")

    freshest = min(ages)
    detail = _age_detail(freshest)
    return healthy(detail) if freshest <= WORKER_STALE_AFTER else unhealthy(detail)


async def _check_worker(
    settings: Settings, local_prefect: LocalPrefect | None
) -> Check:
    if settings.prefect_embedded:
        serving = local_prefect is not None and local_prefect.is_serving
        return healthy() if serving else unhealthy("serve threads not running")
    return await _check_worker_deployments(settings)


def _agent_runtime_check(runtime: str, image_digest: str | None) -> Check:
    """The reported-runtime half of `_check_agent`, split out to keep the
    return-statement count in either function low."""
    if runtime == "unsafe-process":
        return unconfined("unsafe-process")
    if runtime == "microvm":
        if image_digest is None:
            return unhealthy("microvm runtime reports no image digest")
        return healthy(f"microvm {image_digest}")
    return healthy("disabled")


async def _check_agent(settings: Settings) -> Check:
    """The assistant's exec spawner: skipped on a server without the
    assistant configured, `unconfined` (not unhealthy) when it honestly
    reports running unsafely, `unhealthy` when its runtime disagrees with
    this process's setting. The boot-time `verify_agent_runtime` skips that
    comparison while the agent is still coming up, so this is where a
    misconfigured pair surfaces afterwards.
    """
    if not settings.agent_enabled:
        return SKIPPED

    probe = await probe_agent()
    if not probe.reachable:
        return unhealthy("agent service unreachable")
    if probe.health is None:
        return unhealthy("agent service health payload is not understood")
    expected = settings.resolved_agent_exec_runtime
    if probe.health.runtime != expected:
        return unhealthy(
            f"agent reports runtime {probe.health.runtime}, "
            f"AGENT_EXEC_RUNTIME={expected}"
        )

    return _agent_runtime_check(probe.health.runtime, probe.health.image_digest)


def _check_runs(settings: Settings) -> Check:
    """The resolved run runtime, not a probe. It is this process's own config,
    not a remote spawner to ask, so `disabled` and `microvm` always report
    healthy since a lying config fails the real confined run tests instead.
    A server-mode `unsafe-process` mirrors the agent check's `unconfined`
    convention (an honestly reported unsafe runtime, not a failure); local
    mode always resolves to `unsafe-process` too but stays plain healthy,
    since single-user local mode has no other runtime to choose. `detail`
    stays the resolved runtime verbatim either way, `checks["runs"]` is the
    integration suite's own signal for which shape the stack came up in.
    """
    runtime = settings.resolved_run_runtime
    # The configured field is server-only, local mode's resolved one stays healthy.
    if settings.run_runtime == "unsafe-process":
        return unconfined(runtime)
    return healthy(runtime)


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
    runs_check = _check_runs(settings)
    # Each of these carries its own ~3s outbound budget; run them concurrently
    # so an unreachable agent and a hanging prefect API don't sum past the
    # compose healthcheck's own 5s client timeout.
    (
        prefect_check,
        worker_check,
        agent_check,
    ) = await asyncio.gather(
        _check_prefect(settings),
        _check_worker(settings, local_prefect),
        _check_agent(settings),
    )
    checks: dict[str, Check] = {
        "database": database_check,
        "cache": cache_check,
        "prefect": prefect_check,
        "worker": worker_check,
        "agent": agent_check,
        "runs": runs_check,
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
