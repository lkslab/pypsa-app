"""Probe and boot-time verification of the exec host.

`probe_exec_host` never raises, mirroring `ComputeBackend.health()` itself: an
unreachable or unparsable exec host is a value, not an exception.
`verify_exec_host_runtime` is the one function here that can raise, and only
for a real mismatch between `EXEC_RUNTIME` and what the exec host reports. An
exec host that simply isn't reachable yet only warns.
"""

import asyncio
import logging
from typing import NamedTuple

from pydantic import ValidationError

from pypsa_app.backend.settings import Settings
from runner.exechost.client import ExecHostClient
from runner.models import HealthResponse

logger = logging.getLogger(__name__)

__all__ = [
    "ExecHostMismatchError",
    "ExecHostProbe",
    "probe_exec_host",
    "verify_exec_host_runtime",
]


class ExecHostProbe(NamedTuple):
    """The outcome of probing the exec host: never raises, always tells a story."""

    reachable: bool
    health: HealthResponse | None
    error: str


class ExecHostMismatchError(RuntimeError):
    """The exec host's reported runtime disagrees with this process's config."""


async def probe_exec_host(
    settings: Settings,
    *,
    timeout: float = 3.0,  # noqa: ASYNC109 bounds the probe, not a context manager
) -> ExecHostProbe:
    """GET the exec host's `/health`. Never raises."""
    if not (settings.exec_host_url and settings.exec_host_secret):
        return ExecHostProbe(
            reachable=False, health=None, error="EXEC_HOST_URL is not set"
        )
    client = ExecHostClient(settings.exec_host_url, settings.exec_host_secret)
    try:
        try:
            health = await asyncio.wait_for(client.health(), timeout)
        finally:
            await client.aclose()
    except (ValidationError, ValueError) as exc:
        return ExecHostProbe(reachable=True, health=None, error=str(exc))
    except Exception as exc:
        # The client raises runner's own `TransportError` (a module this layer
        # may not import) when the host is down, or a mapped runner error for
        # a non-2xx answer; neither is a usable health report.
        logger.debug("Exec host health probe failed", exc_info=True)
        return ExecHostProbe(reachable=False, health=None, error=str(exc))
    return ExecHostProbe(reachable=True, health=health, error="")


async def verify_exec_host_runtime(settings: Settings) -> None:
    """Refuse to boot when `EXEC_RUNTIME` disagrees with what the exec host reports.

    Local mode runs in process and a server without runs or the assistant has
    no exec host to ask, so both are no-ops. Unreachable only warns: a host
    that hasn't started yet is a deployment fact this process cannot
    diagnose, not a misconfiguration.
    """
    if not settings.exec_host_url or not (
        settings.exec_active or settings.agent_enabled
    ):
        return

    probe = await probe_exec_host(settings)
    if not probe.reachable:
        logger.warning("Exec host unreachable: %s", probe.error)
        return
    if probe.health is None:
        msg = "Exec host health payload is not understood"
        raise ExecHostMismatchError(msg)

    reported = probe.health.runtime
    expected = settings.resolved_exec_runtime
    if reported != expected:
        msg = f"EXEC_RUNTIME={expected} but the exec host reports runtime {reported}"
        raise ExecHostMismatchError(msg)

    if reported == "microvm" and probe.health.image_digest is None:
        msg = "EXEC_RUNTIME=microvm but the exec host reports no image digest"
        raise ExecHostMismatchError(msg)
