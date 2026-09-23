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
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.spawners import (
    SpawnerHealth,
    SpawnerProbe,
    probe_agent,
    probe_launcher,
)
from pypsa_app.backend.settings import Settings
from pypsa_app.backend.tasks.dispatch import RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.serving import LocalPrefect

logger = logging.getLogger(__name__)

# "unsandboxed" is informational, not a failure: `unsafe-process` is a
# deliberate, honestly-reported deployment choice (see `agent_exec_runtime`'s
# own description), so it never degrades the aggregate `status` the way
# `unhealthy` does.
CheckStatus = Literal["healthy", "unhealthy", "skipped", "unsandboxed"]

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


def _unsandboxed(detail: str) -> Check:
    return {"status": "unsandboxed", "detail": detail}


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


def _agent_runtime_check(runtime: str, image_digest: str | None) -> Check:
    """The reported-runtime half of `_check_agent`, split out to keep the
    return-statement count in either function low."""
    if runtime == "unsafe-process":
        return _unsandboxed("unsafe-process")
    if runtime == "microvm":
        if image_digest is None:
            return _unhealthy("microvm runtime reports no image digest")
        return _healthy(f"microvm {image_digest}")
    return _healthy("disabled")


async def _check_agent(settings: Settings) -> Check:
    """The assistant's exec spawner: skipped where there is none to ask,
    `unsandboxed` (not unhealthy) when it honestly reports running unsafely,
    `unhealthy` when its runtime disagrees with this process's setting. The
    boot-time `verify_agent_runtime` skips that comparison while the agent is
    still coming up, so this is where a misconfigured pair surfaces afterwards.
    """
    if settings.is_local or not settings.agent_enabled:
        return _SKIPPED

    probe = await probe_agent(settings)
    if not probe.reachable:
        return _unhealthy("agent service unreachable")
    if probe.health is None:
        return _unhealthy("agent service health payload is not understood")
    if probe.health.runtime != settings.agent_exec_runtime:
        return _unhealthy(
            f"agent reports runtime {probe.health.runtime}, "
            f"AGENT_EXEC_RUNTIME={settings.agent_exec_runtime}"
        )

    return _agent_runtime_check(probe.health.runtime, probe.health.image_digest)


# The same ~3s budget /health gives every other outbound probe (prefect,
# worker). `HttpComputeBackend.health()` itself carries the adapter's much
# longer request timeout (30s, `compute/http.py`'s DEFAULT_TIMEOUT), so a
# packet-dropping launcher must not be allowed to hold /health open past what
# the compose healthcheck's own client (5s) will wait for.
SNAKEDISPATCH_PROBE_TIMEOUT = 3.0


def _snakedispatch_entry(name: str, health: SpawnerHealth) -> str:
    """One backend's `healthy`-detail entry. A `microvm` backend's carries its
    digest, size and cap so an operator can read capacity off `/health`
    without a separate launcher query. Every other runtime stays the plain
    `name=runtime` this check has always reported."""
    if health.runtime == "microvm":
        return (
            f"{name}=microvm {health.image_digest} "
            f"{health.vm_cpus}c/{health.vm_memory_mib}MiB max_vms={health.max_vms}"
        )
    return f"{name}={health.runtime}"


async def _check_snakedispatch(settings: Settings, registry: BackendRegistry) -> Check:
    """Every registered launcher backend, probed concurrently: `unhealthy`
    naming any backend still hanging past the budget, any that is unreachable,
    or any that reports a non-`ok` status; `unsandboxed` (not unhealthy)
    naming any that honestly reports running unsafely; skipped with none
    configured; `healthy` with each backend's reported runtime otherwise.
    """
    backends = registry.all_backends()
    if settings.is_local or not backends:
        return _SKIPPED

    names = [
        registry.get_name(backend_id) or str(backend_id) for backend_id in backends
    ]
    tasks = [
        asyncio.create_task(asyncio.to_thread(probe_launcher, backend))
        for backend in backends.values()
    ]
    done, pending = await asyncio.wait(tasks, timeout=SNAKEDISPATCH_PROBE_TIMEOUT)

    hung = sorted(
        name for name, task in zip(names, tasks, strict=True) if task in pending
    )
    if hung:
        for task in pending:
            task.cancel()
        logger.warning(
            "snakedispatch health check exceeded its %.1fs budget, still "
            "waiting on: %s",
            SNAKEDISPATCH_PROBE_TIMEOUT,
            ", ".join(hung),
        )

    probes: dict[str, SpawnerProbe] = {
        name: task.result()
        for name, task in zip(names, tasks, strict=True)
        if task in done
    }

    unreachable = sorted(name for name, probe in probes.items() if not probe.reachable)
    failures = [
        f"unreachable: {', '.join(unreachable)}" if unreachable else "",
        f"timed out: {', '.join(hung)}" if hung else "",
    ]
    if any(failures):
        return _unhealthy("; ".join(part for part in failures if part))

    degraded = sorted(
        name
        for name, probe in probes.items()
        if probe.health is not None and probe.health.status != "ok"
    )
    if degraded:
        return _unhealthy(f"degraded: {', '.join(degraded)}")

    unsandboxed = sorted(
        name
        for name, probe in probes.items()
        if probe.health is not None and probe.health.runtime == "unsafe-process"
    )
    if unsandboxed:
        return _unsandboxed(f"unsandboxed: {', '.join(unsandboxed)}")

    detail = ", ".join(
        _snakedispatch_entry(name, probe.health)
        for name, probe in sorted(probes.items())
        if probe.health is not None
    )
    return _healthy(detail)


async def check_health(
    settings: Settings,
    *,
    local_prefect: LocalPrefect | None,
    backend_registry: BackendRegistry,
) -> HealthReport:
    """The report `/health` publishes, one status per dependency plus an overall status.

    `unhealthy` when the database is down, `degraded` when only some other
    check failed, `healthy` otherwise. `unsandboxed` is informational (an
    honestly reported unsafe runtime, not a failure) and never degrades the
    aggregate. `checks` never disagrees with `status` about whether the app
    can serve requests.
    """
    database_check = await _check_database()
    cache_check = _check_cache(settings)
    # Each of these carries its own ~3s outbound budget; run them concurrently
    # so an unreachable agent and a hanging launcher don't sum past the
    # compose healthcheck's own 5s client timeout.
    (
        prefect_check,
        worker_check,
        agent_check,
        snakedispatch_check,
    ) = await asyncio.gather(
        _check_prefect(settings),
        _check_worker(settings, local_prefect),
        _check_agent(settings),
        _check_snakedispatch(settings, backend_registry),
    )
    checks: dict[str, Check] = {
        "database": database_check,
        "cache": cache_check,
        "prefect": prefect_check,
        "worker": worker_check,
        "agent": agent_check,
        "snakedispatch": snakedispatch_check,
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
