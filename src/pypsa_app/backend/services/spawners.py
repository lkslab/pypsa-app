"""Boot-time verification of both spawners, and the shared health payload shape
each one answers with.

`SpawnerHealth` unifies the agent's ad hoc JSON `/health` payload and the
launcher's own `snakedispatch.models.HealthResponse` into one shape this
process reads regardless of which spawner reported it (`extra="ignore"`
tolerates whichever spawner-specific fields the other doesn't have, e.g.
`transport`). `probe_agent`/`probe_launcher` never raise, mirroring
`ComputeBackend.health()` itself: an unreachable or unparseable spawner is a
value, not an exception. `verify_agent_runtime` is the one function here that
can raise, and only for a real mismatch between what this process is
configured to expect and what the agent reports — an agent that simply isn't
reachable yet only warns, the same way `probe_backends` treats an unreachable
launcher as a deployment fact rather than a boot failure.
"""

import logging
from typing import Literal, NamedTuple

import httpx
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.compute import ComputeBackend
from pypsa_app.backend.settings import Settings

logger = logging.getLogger(__name__)

# Kept local rather than imported from `agent.runtime.Runtime`: importing the
# agent package from the backend is not one of the two sanctioned exceptions
# (see CLAUDE.md), so the app carries its own copy of this vocabulary, the
# same way `Settings.agent_exec_runtime` already does.
Runtime = Literal["microvm", "disabled", "unsafe-process"]

__all__ = [
    "SpawnerHealth",
    "SpawnerMismatchError",
    "SpawnerProbe",
    "probe_agent",
    "probe_launcher",
    "verify_agent_runtime",
]


class SpawnerHealth(BaseModel):
    """The health fields this process cares about, from either spawner."""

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
    settings: Settings,
    *,
    timeout: float = 3.0,  # noqa: ASYNC109 passed to httpx, not a context manager
) -> SpawnerProbe:
    """GET the agent service's `/health`. Never raises."""
    url = f"{settings.agent_service_url}/health"
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, timeout=timeout)
    except httpx.HTTPError as exc:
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


def probe_launcher(backend: ComputeBackend) -> SpawnerProbe:
    """Wrap `ComputeBackend.health()`, which never raises, into a `SpawnerProbe`."""
    health = backend.health()
    if health is None:
        return SpawnerProbe(reachable=False, health=None, error="unreachable")
    parsed = SpawnerHealth.model_validate(health.model_dump())
    return SpawnerProbe(reachable=True, health=parsed, error="")


async def verify_agent_runtime(settings: Settings) -> None:
    """Refuse to boot when this process's agent runtime disagrees with what the
    agent service itself reports.

    No-op in local mode (there is no separate agent service to ask) and when
    the agent isn't configured. Unreachable only warns: a service that hasn't
    started yet, or isn't deployed at all, is a deployment fact this process
    cannot diagnose, not a misconfiguration. The hosted-profile refusal is
    deliberately not wired here, it depends on a profile that does not exist
    yet.
    """
    if settings.is_local or not settings.agent_enabled:
        return

    probe = await probe_agent(settings)
    if not probe.reachable:
        logger.warning(
            "Agent service unreachable at %s: %s",
            settings.agent_service_url,
            probe.error,
        )
        return
    if probe.health is None:
        msg = "Agent service health payload is not understood"
        raise SpawnerMismatchError(msg)

    reported = probe.health.runtime
    if reported != settings.agent_exec_runtime:
        msg = (
            f"AGENT_EXEC_RUNTIME={settings.agent_exec_runtime} but the agent "
            f"service reports runtime {reported}"
        )
        raise SpawnerMismatchError(msg)

    if reported == "microvm" and probe.health.image_digest is None:
        msg = "AGENT_EXEC_RUNTIME=microvm but the agent service reports no image digest"
        raise SpawnerMismatchError(msg)
