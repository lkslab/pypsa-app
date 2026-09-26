"""Boot-time verification of both spawners, and the shared health payload shape
each one answers with.

`SpawnerHealth` unifies the agent's ad hoc JSON `/health` payload and the
launcher's own `snakedispatch.models.HealthResponse` into one shape this
process reads regardless of which spawner reported it (`extra="ignore"`
tolerates whichever spawner-specific fields the other doesn't have, e.g.
`transport`). `probe_agent`/`probe_launcher` never raise, mirroring
`ComputeBackend.health()` itself: an unreachable or unparsable spawner is a
value, not an exception. `verify_agent_runtime` is the one function here that
can raise, and only for a real mismatch between what this process is
configured to expect and what the agent reports — an agent that simply isn't
reachable yet only warns, the same way `verify_launcher_runtimes` treats an
unreachable launcher as a deployment fact rather than a boot failure.
"""

import logging
from typing import TYPE_CHECKING, Literal, NamedTuple

import httpx
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.runs.compute import ComputeBackend
from pypsa_app.backend.settings import Settings
from snakedispatch.models import vm_headroom_mib

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)

# Kept local rather than imported from `agent.runtime.Runtime`: importing the
# agent package from the backend is not one of the two sanctioned exceptions
# (see CLAUDE.md), so the app carries its own copy of this vocabulary, the
# same way `Settings.agent_exec_runtime` already does.
Runtime = Literal["microvm", "disabled", "unsafe-process", "slurm"]

__all__ = [
    "SpawnerHealth",
    "SpawnerMismatchError",
    "SpawnerProbe",
    "probe_agent",
    "probe_launcher",
    "verify_agent_runtime",
    "verify_launcher_runtimes",
]


class SpawnerHealth(BaseModel):
    """The health fields this process cares about, from either spawner.

    `vm_cpus`, `vm_memory_mib`, `max_vms` and `host_memory_mib` are only ever
    set by a launcher (`snakedispatch.models.HealthResponse`), and only for a
    `microvm` runtime. The agent's own `/health` payload never carries them.
    """

    model_config = ConfigDict(extra="ignore")

    status: str
    runtime: Runtime
    image_digest: str | None = None
    kvm_available: bool | None = None
    vm_cpus: int | None = None
    vm_memory_mib: int | None = None
    max_vms: int | None = None
    host_memory_mib: int | None = None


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


def verify_launcher_runtimes(settings: Settings, registry: "BackendRegistry") -> None:
    """The one boot-time probe over every compute backend: logs each one's
    reachability and reported runtime, then refuses to boot when a `microvm`
    backend's own reported capacity cannot honor `settings.run_vm_slots`.

    Used to be two round-trips per backend — a `probe_backends` health check
    logging INFO/WARNING, immediately followed by this function's own probe
    for the capacity check — so this now owns both, probing each backend once.

    No-op in local mode (local runs execute in-process, so there is no
    capacity check to run there) and when the registry holds none.
    Unreachable only warns, the same deployment-fact treatment
    `verify_agent_runtime` gives an agent that isn't up yet. Only a
    `microvm` backend is checked for capacity; every other reported runtime
    only gets the reachability/status logging above.
    """
    if settings.is_local:
        return

    for backend_id, backend in registry.all_backends().items():
        name = registry.get_name(backend_id) or str(backend_id)
        probe = probe_launcher(backend)
        if not probe.reachable:
            logger.warning(
                "Compute backend %s unreachable at startup: %s", name, probe.error
            )
            continue

        health = probe.health
        if health is None:  # pragma: no cover - reachable implies a parsed payload
            continue
        if health.status != "ok":
            logger.warning(
                "Compute backend %s degraded at startup (status=%s, runtime=%s)",
                name,
                health.status,
                health.runtime,
            )
        else:
            logger.info(
                "Compute backend %s connected (runtime=%s)", name, health.runtime
            )

        if health.runtime != "microvm":
            continue

        if health.image_digest is None:
            msg = f"Compute backend {name} reports runtime microvm with no image digest"
            raise SpawnerMismatchError(msg)

        slots = settings.run_vm_slots
        if health.max_vms is None:
            msg = f"Compute backend {name} reports runtime microvm with no max_vms"
            raise SpawnerMismatchError(msg)
        if slots > health.max_vms:
            msg = (
                f"RUN_VM_SLOTS={slots} exceeds the hard cap "
                f"max_vms={health.max_vms} of compute backend {name}"
            )
            raise SpawnerMismatchError(msg)

        if health.vm_memory_mib is None or health.host_memory_mib is None:
            msg = (
                f"Compute backend {name} reports runtime microvm with no "
                "vm_memory_mib/host_memory_mib"
            )
            raise SpawnerMismatchError(msg)
        headroom = vm_headroom_mib(slots)
        if slots * health.vm_memory_mib > health.host_memory_mib - headroom:
            msg = (
                f"RUN_VM_SLOTS={slots} x {health.vm_memory_mib} MiB exceeds "
                f"{health.host_memory_mib} MiB minus {headroom} MiB headroom "
                f"on compute backend {name}"
            )
            raise SpawnerMismatchError(msg)
