"""Deep health checks, one verdict per dependency, computed at request time.

This module aggregates injected probes. Each dependency's check lives beside
what it probes, and `boot.install_health_probes` picks the set for the
deployment shape. Nothing here is in-process state. A server-mode run finishes
in the worker process, so the only honest way to know whether the worker is
alive is to ask Prefect, not to count something the API process itself tracked.
"""

import asyncio
import logging
from collections.abc import Sequence
from typing import Literal, Protocol, TypedDict

logger = logging.getLogger(__name__)

# "unconfined" is informational, not a failure: `unsafe-process` is a
# deliberate, honestly-reported deployment choice (see `agent_exec_runtime`'s
# own description), so it never degrades the aggregate `status` the way
# `unhealthy` does.
CheckStatus = Literal["healthy", "unhealthy", "skipped", "unconfined"]

PROBE_TIMEOUT = 3.0


class Check(TypedDict):
    status: CheckStatus
    detail: str  # "" when healthy, unless the detail is the point (e.g. cache type)


SKIPPED: Check = {"status": "skipped", "detail": ""}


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


async def _guarded(probe: Probe) -> Check:
    """One probe inside the shared budget, a timeout or a raise becomes `unhealthy`."""
    try:
        return await asyncio.wait_for(probe.check(), PROBE_TIMEOUT)
    except TimeoutError:
        return unhealthy(f"no answer within {PROBE_TIMEOUT:.0f}s")
    except Exception as exc:
        logger.debug("Health probe %s failed", probe.name, exc_info=True)
        return unhealthy(str(exc))


async def check_health(
    probes: Sequence[Probe],
    *,
    version: str,
    mode: Literal["local", "server"],
) -> HealthReport:
    """The report `/health` publishes, one status per probe plus an overall status.

    `unhealthy` when the database is down, `degraded` when only some other
    check failed, `healthy` otherwise. `unconfined` is informational (an
    honestly reported unsafe runtime, not a failure) and never degrades the
    aggregate. `checks` never disagrees with `status` about whether the app
    can serve requests.

    The probes run concurrently, so an unreachable agent and a hanging prefect
    API don't sum past the compose healthcheck's own 5s client timeout.
    """
    results = await asyncio.gather(*(_guarded(probe) for probe in probes))
    checks = {probe.name: result for probe, result in zip(probes, results, strict=True)}

    database = checks.get("database")
    if database is not None and database["status"] == "unhealthy":
        status: Literal["healthy", "degraded", "unhealthy"] = "unhealthy"
    elif any(check["status"] == "unhealthy" for check in checks.values()):
        status = "degraded"
    else:
        status = "healthy"

    return {"status": status, "version": version, "mode": mode, "checks": checks}
