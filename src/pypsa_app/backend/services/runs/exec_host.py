"""Probe and boot-time verification of the exec host.

`verify_exec_host_runtime` raises on a runtime mismatch, never on an unreachable host.
"""

import asyncio
import logging
import shutil
from typing import NamedTuple

from pydantic import ValidationError

from pypsa_app.backend.observability.health import (
    CLIENT_TIMEOUT,
    Check,
    healthy,
    unconfined,
    unhealthy,
)
from pypsa_app.backend.settings import Settings, current
from runner.exechost.client import ExecHostClient
from runner.models import HealthResponse

logger = logging.getLogger(__name__)

__all__ = [
    "ExecHostHealthProbe",
    "ExecHostMismatchError",
    "ExecHostProbe",
    "in_process_pixi_missing",
    "probe_exec_host",
    "verify_exec_host_runtime",
]


class ExecHostProbe(NamedTuple):
    """The outcome of probing the exec host."""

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
            await client.stop()
    except (ValidationError, ValueError) as exc:
        return ExecHostProbe(reachable=True, health=None, error=str(exc))
    except Exception as exc:
        # The client raises runner errors this layer may not import.
        logger.debug("Exec host health probe failed", exc_info=True)
        return ExecHostProbe(reachable=False, health=None, error=str(exc))
    return ExecHostProbe(reachable=True, health=health, error="")


async def verify_exec_host_runtime(settings: Settings) -> None:
    """Refuse to boot when `EXEC_RUNTIME` disagrees with what the exec host reports."""
    if not settings.exec_host_url or not settings.exec_active:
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


def _exec_runtime_check(runtime: str, image_digest: str | None) -> Check:
    """The reported-runtime half of `ExecHostHealthProbe`."""
    if runtime == "unsafe-process":
        return unconfined("unsafe-process")
    if runtime == "microvm":
        if image_digest is None:
            return unhealthy("microvm runtime reports no image digest")
        return healthy(f"microvm {image_digest}")
    return healthy("disabled")


def in_process_pixi_missing(settings: Settings) -> bool:
    """Whether jobs run in this process but `PIXI_PATH` resolves to nothing.

    Looked up on every call, so installing pixi while the app runs clears it.
    A remote exec host brings its own pixi.
    """
    if not settings.exec_active or settings.exec_host_url:
        return False
    return shutil.which(settings.pixi_path) is None


class ExecHostHealthProbe:
    """The exec host that runs jobs and tool calls.

    A healthy microvm `detail` must start with `microvm `, which tests read.
    """

    name = "exec_host"

    async def check(self) -> Check:
        settings = current()
        if not settings.exec_host_url:
            if in_process_pixi_missing(settings):
                return unhealthy(f"pixi not found (PIXI_PATH={settings.pixi_path})")
            return healthy("unsafe-process")
        probe = await probe_exec_host(settings, timeout=CLIENT_TIMEOUT)
        if not probe.reachable:
            return unhealthy("exec host unreachable")
        if probe.health is None:
            return unhealthy("exec host health payload is not understood")
        expected = settings.resolved_exec_runtime
        reported = probe.health.runtime
        if reported != expected:
            return unhealthy(
                f"exec host reports runtime {reported}, EXEC_RUNTIME={expected}"
            )
        return _exec_runtime_check(reported, probe.health.image_digest)
