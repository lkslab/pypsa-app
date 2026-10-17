"""The ephemeral local Prefect wiring and the worker health probes.

No flows are served: runs and short tasks execute from ``jobs`` rows. What
remains is the environment local mode still points Prefect at, and probes that
report the worker as healthy with nothing to serve.
"""

import logging
import os

import httpx
from prefect.context import refresh_global_settings_context

from pypsa_app.backend.observability.health import (
    CLIENT_TIMEOUT,
    Check,
    healthy,
    unhealthy,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


def _configure_ephemeral_prefect() -> None:
    """Point Prefect at ``data_dir`` and let it run its API in-process.

    In the environment so the flow-run subprocesses inherit it, and refreshed
    into the global settings context because Prefect froze that at import time
    and would otherwise never see these values in this process.
    """
    prefect_home = settings.data_dir_path / "prefect"
    (prefect_home / "results").mkdir(parents=True, exist_ok=True)
    os.environ["PREFECT_HOME"] = str(prefect_home)
    os.environ["PREFECT_SERVER_ALLOW_EPHEMERAL_MODE"] = "true"
    os.environ["PREFECT_SERVER_ANALYTICS_ENABLED"] = "false"
    # Vacuum finished flow runs so the local SQLite stays bounded. Durable
    # history lives in the app DB.
    os.environ["PREFECT_SERVER_SERVICES_DB_VACUUM_ENABLED"] = "events,flow_runs"
    os.environ["PREFECT_LOCAL_STORAGE_PATH"] = str(prefect_home / "results")
    refresh_global_settings_context()


class LocalPrefect:
    """The local-mode ephemeral Prefect wiring, one instance per process.

    Lives on ``app.state.local_prefect``, started once from the lifespan. It
    configures the environment and serves nothing.
    """

    def __init__(self) -> None:
        self._configured = False

    def start(self) -> None:
        """Configure the ephemeral Prefect environment. Idempotent."""
        if self._configured:
            return
        _configure_ephemeral_prefect()
        self._configured = True


class PrefectProbe:
    name = "prefect"

    async def check(self) -> Check:
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{settings.prefect_api_url}/health", timeout=CLIENT_TIMEOUT
                )
        except httpx.HTTPError as exc:
            return unhealthy(str(exc))
        if response.is_success:
            return healthy()
        return unhealthy(f"HTTP {response.status_code}")


class LocalWorkerProbe:
    name = "worker"

    async def check(self) -> Check:
        return healthy("no served flows")


class ServerWorkerProbe(LocalWorkerProbe):
    """The server-mode worker probe, identical until the worker liveness probe lands."""
