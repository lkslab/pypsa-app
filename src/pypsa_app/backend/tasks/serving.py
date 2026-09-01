"""Publishing the background flows to a Prefect serve loop.

One deployment per flow, all sharing a single deployment name, so a caller can
address any of them as ``{flow.name}/{DEPLOYMENT_NAME}``. Local mode serves them
in-process against an ephemeral API. Server mode serves the same table from a
separate worker process (see :mod:`pypsa_app.worker`).
"""

import logging
import os
import threading
from typing import Any, cast

from prefect import serve
from prefect.context import refresh_global_settings_context
from prefect.deployments.runner import RunnerDeployment
from prefect.flows import Flow

from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.flows import (
    create_workspace_flow,
    get_explore_flow,
    get_plot_flow,
    get_statistics_batch_flow,
    get_statistics_flow,
    import_network_from_file_flow,
    import_network_from_url_flow,
    register_cloned_workflow_flow,
)

logger = logging.getLogger(__name__)

DEPLOYMENT_NAME = "pypsa-app"

CONCURRENCY_ENV_VAR = "PREFECT_WORKER_CONCURRENCY"
DEFAULT_CONCURRENCY = 2

SERVED_FLOWS: tuple[Flow[Any, Any], ...] = (
    get_statistics_flow,
    get_statistics_batch_flow,
    get_plot_flow,
    get_explore_flow,
    create_workspace_flow,
    register_cloned_workflow_flow,
    import_network_from_file_flow,
    import_network_from_url_flow,
)

_serve_thread: threading.Thread | None = None


def all_deployments() -> list[RunnerDeployment]:
    """Every background flow, deployed under the shared deployment name."""
    # to_deployment is sync-compatible, awaitable only when called from async code.
    return [
        cast("RunnerDeployment", flow.to_deployment(name=DEPLOYMENT_NAME))
        for flow in SERVED_FLOWS
    ]


def concurrency_limit() -> int:
    """How many flow runs one serve loop executes at once."""
    raw = os.environ.get(CONCURRENCY_ENV_VAR)
    if not raw:
        return DEFAULT_CONCURRENCY
    try:
        return int(raw)
    except ValueError:
        logger.warning(
            "Ignoring non-integer %s=%r, using %d",
            CONCURRENCY_ENV_VAR,
            raw,
            DEFAULT_CONCURRENCY,
        )
        return DEFAULT_CONCURRENCY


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


def start_local_prefect() -> None:
    """Serve the background flows in this process, on a daemon thread.

    Idempotent, a second call while already serving is a no-op. There is no
    graceful stop. The thread is a daemon and dies with the process, which is
    what local mode wants from a desktop app being closed.
    """
    global _serve_thread  # noqa: PLW0603
    if _serve_thread is not None:
        return

    _configure_ephemeral_prefect()
    limit = concurrency_limit()

    def _serve() -> None:
        # serve() owns the thread forever. It only returns on interpreter exit.
        serve(*all_deployments(), limit=limit, print_starting_message=False)

    _serve_thread = threading.Thread(target=_serve, name="prefect-serve", daemon=True)
    _serve_thread.start()
    logger.info("Local Prefect serve loop started, concurrency %d", limit)
