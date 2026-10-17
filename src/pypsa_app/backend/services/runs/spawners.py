"""Boot-time verification of the agent spawner, and the shared health payload
shape it answers with.

`SpawnerHealth` reads the agent's ad hoc JSON `/health` payload
(`extra="ignore"` tolerates fields this process does not look at).
`probe_agent` never raises, mirroring `ComputeBackend.health()` itself. An
unreachable or unparsable spawner is a value, not an exception.
`verify_agent_runtime` is the one function here that can raise, and only for
a real mismatch between what this process is configured to expect and what
the agent reports. An agent that simply isn't reachable yet only warns.
"""

import logging
from typing import TYPE_CHECKING, Literal, NamedTuple

import httpx
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.agent.endpoint import agent_client
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.settings import Settings, settings

if TYPE_CHECKING:
    from pypsa_app.backend.observability.health import Check

logger = logging.getLogger(__name__)

# Local copy because `runner.percall.runtime.Runtime` lacks `slurm`.
Runtime = Literal["microvm", "disabled", "unsafe-process", "slurm"]

__all__ = [
    "AgentProbe",
    "SpawnerHealth",
    "SpawnerMismatchError",
    "SpawnerProbe",
    "probe_agent",
    "verify_agent_runtime",
]


class SpawnerHealth(BaseModel):
    """The agent's `/health` payload fields this process cares about."""

    model_config = ConfigDict(extra="ignore")

    status: str
    runtime: Runtime
    image_digest: str | None = None
    kvm_available: bool | None = None


class SpawnerProbe(NamedTuple):
    """The outcome of probing one spawner: never raises, always tells a story."""

    reachable: bool
    health: SpawnerHealth | None
    error: str


class SpawnerMismatchError(RuntimeError):
    """The agent service's reported runtime disagrees with this process's config."""


async def probe_agent(
    *,
    timeout: float = 3.0,  # noqa: ASYNC109 passed to httpx, not a context manager
) -> SpawnerProbe:
    """GET the agent service's `/health` through the agent endpoint. Never raises."""
    try:
        async with agent_client(httpx.Timeout(timeout)) as client:
            response = await client.get("/health")
    except (httpx.HTTPError, AgentServiceError) as exc:
        return SpawnerProbe(reachable=False, health=None, error=str(exc))
    if not response.is_success:
        return SpawnerProbe(
            reachable=False, health=None, error=f"HTTP {response.status_code}"
        )
    try:
        # `.json()` itself raises `json.JSONDecodeError` (a `ValueError`) on a
        # non-JSON body, and pydantic's `ValidationError` also subclasses
        # `ValueError`, so one except covers both malformed-body cases.
        health = SpawnerHealth.model_validate(response.json())
    except ValueError as exc:
        return SpawnerProbe(reachable=True, health=None, error=str(exc))
    return SpawnerProbe(reachable=True, health=health, error="")


async def verify_agent_runtime(settings: Settings) -> None:
    """Refuse to boot when this process's agent runtime disagrees with what the
    agent service itself reports.

    Local mode always checks (against `unsafe-process`); server mode is a no-op
    when the agent isn't configured. Unreachable only warns: a service that hasn't
    started yet, or isn't deployed at all, is a deployment fact this process
    cannot diagnose, not a misconfiguration. The hosted-profile refusal is
    deliberately not wired here, it depends on a profile that does not exist
    yet.
    """
    if not settings.agent_enabled:
        return

    probe = await probe_agent()
    if not probe.reachable:
        logger.warning(
            "Agent service unreachable: %s",
            probe.error,
        )
        return
    if probe.health is None:
        msg = "Agent service health payload is not understood"
        raise SpawnerMismatchError(msg)

    reported = probe.health.runtime
    expected = settings.resolved_agent_exec_runtime
    if reported != expected:
        msg = (
            f"AGENT_EXEC_RUNTIME={expected} but the agent "
            f"service reports runtime {reported}"
        )
        raise SpawnerMismatchError(msg)

    if reported == "microvm" and probe.health.image_digest is None:
        msg = "AGENT_EXEC_RUNTIME=microvm but the agent service reports no image digest"
        raise SpawnerMismatchError(msg)


class AgentProbe:
    """The assistant's exec spawner: `unconfined` (not unhealthy) when it
    honestly reports running unsafely, `unhealthy` when its runtime disagrees
    with this process's setting. The boot-time `verify_agent_runtime` skips
    that comparison while the agent is still coming up, so this is where a
    misconfigured pair surfaces afterwards.
    """

    name = "agent"

    async def check(self) -> "Check":  # noqa: PLR0911 -- one return per verdict
        # Deferred: `health` still imports this module for the legacy
        # `_check_agent`, so a top-level import back would be a cycle. It
        # moves to the top with that legacy code.
        from pypsa_app.backend.observability.health import (  # noqa: PLC0415 -- cycle through legacy health imports, hoisted in Task 2
            healthy,
            unconfined,
            unhealthy,
        )

        probe = await probe_agent()
        if not probe.reachable:
            return unhealthy("agent service unreachable")
        if probe.health is None:
            return unhealthy("agent service health payload is not understood")
        reported = probe.health.runtime
        expected = settings.resolved_agent_exec_runtime
        if reported != expected:
            return unhealthy(
                f"agent reports runtime {reported}, AGENT_EXEC_RUNTIME={expected}"
            )
        if reported == "unsafe-process":
            return unconfined("unsafe-process")
        if reported == "microvm":
            digest = probe.health.image_digest
            if digest is None:
                return unhealthy("microvm runtime reports no image digest")
            return healthy(f"microvm {digest}")
        return healthy("disabled")
