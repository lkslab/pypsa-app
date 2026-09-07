"""Publishing the background flows to a Prefect serve loop.

One deployment per flow, all sharing a single deployment name, so a caller can
address any of them as ``{flow.name}/{DEPLOYMENT_NAME}``. Local mode serves them
in-process against an ephemeral API. Server mode serves the same table from a
separate worker process (see :mod:`pypsa_app.worker`).

Runs get a serve loop of their own. A workflow run occupies its slot for hours,
so it must not sit in the same concurrency budget as the short interactive
tasks the UI waits on.
"""

import logging
import os
import threading
from collections.abc import Callable
from typing import Any

from prefect import serve
from prefect.context import refresh_global_settings_context
from prefect.deployments.runner import RunnerDeployment
from prefect.flows import Flow

from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.flows import (
    create_workspace_flow,
    get_plot_flow,
    get_statistics_batch_flow,
    get_statistics_flow,
    import_network_from_file_flow,
    import_network_from_url_flow,
    register_cloned_workflow_flow,
)
from pypsa_app.backend.tasks.run_hpc import run_workflow_snakedispatch_flow
from pypsa_app.backend.tasks.run_local import run_workflow_local_flow

logger = logging.getLogger(__name__)

DEPLOYMENT_NAME = "pypsa-app"
RUN_DEPLOYMENT_NAME = "pypsa-app-runs"

CONCURRENCY_ENV_VAR = "PREFECT_WORKER_CONCURRENCY"
DEFAULT_CONCURRENCY = 2

RUN_CONCURRENCY_ENV_VAR = "PYPSA_RUN_CONCURRENCY"
DEFAULT_RUN_CONCURRENCY = 1

SERVED_FLOWS: tuple[Flow[Any, Any], ...] = (
    get_statistics_flow,
    get_statistics_batch_flow,
    get_plot_flow,
    create_workspace_flow,
    register_cloned_workflow_flow,
    import_network_from_file_flow,
    import_network_from_url_flow,
)

RUN_SERVED_FLOWS: tuple[Flow[Any, Any], ...] = (
    run_workflow_local_flow,
    run_workflow_snakedispatch_flow,
)


def _deployments(
    flows: tuple[Flow[Any, Any], ...], name: str
) -> list[RunnerDeployment]:
    # Not Flow.to_deployment: that is async-dispatched, so with an event loop
    # running (the FastAPI lifespan starts the local loops) it hands back a
    # coroutine, which serve() cannot use. from_flow is what it delegates to
    # for a non-storage flow, and it is plainly synchronous in every context.
    return [RunnerDeployment.from_flow(flow=flow, name=name) for flow in flows]


def all_deployments() -> list[RunnerDeployment]:
    """Every background flow, deployed under the shared deployment name."""
    return _deployments(SERVED_FLOWS, DEPLOYMENT_NAME)


def run_deployments() -> list[RunnerDeployment]:
    """The workflow-run flows, deployed under the runs deployment name."""
    return _deployments(RUN_SERVED_FLOWS, RUN_DEPLOYMENT_NAME)


def _limit_from_env(env_var: str, default: int) -> int:
    """A concurrency limit read from the environment, or ``default``."""
    raw = os.environ.get(env_var)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r, using %d", env_var, raw, default)
        return default


def concurrency_limit() -> int:
    """How many flow runs one serve loop executes at once."""
    return _limit_from_env(CONCURRENCY_ENV_VAR, DEFAULT_CONCURRENCY)


def run_concurrency_limit() -> int:
    """How many workflow runs execute at once. One by default: runs are heavy."""
    return _limit_from_env(RUN_CONCURRENCY_ENV_VAR, DEFAULT_RUN_CONCURRENCY)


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


def _start_serve_thread(
    build: Callable[[], list[RunnerDeployment]], limit: int, name: str
) -> threading.Thread:
    """Run one serve loop on a daemon thread and hand the thread back.

    The deployments are built inside the thread, which owns no event loop, so
    nothing about this depends on where the caller was running.
    """

    def _serve() -> None:
        # serve() owns the thread forever. It only returns on interpreter exit.
        serve(*build(), limit=limit, print_starting_message=False)

    thread = threading.Thread(target=_serve, name=name, daemon=True)
    thread.start()
    return thread


class LocalPrefect:
    """The two local-mode serve loops, owned by one instance per process.

    Lives on ``app.state.local_prefect``, started once from the lifespan.
    There is no graceful stop: the threads are daemons and die with the
    process, which is what local mode wants from a desktop app being closed.
    """

    def __init__(self) -> None:
        self._serve_thread: threading.Thread | None = None
        self._run_serve_thread: threading.Thread | None = None

    @property
    def is_serving(self) -> bool:
        """Whether both local serve loops are up, the local-mode worker health check."""
        return bool(
            self._serve_thread
            and self._serve_thread.is_alive()
            and self._run_serve_thread
            and self._run_serve_thread.is_alive()
        )

    def start(self) -> None:
        """Serve the background flows in this process, on daemon threads.

        Two loops: one for the interactive tasks, one for workflow runs, so a
        run holding its slot for hours never starves a plot request.
        Idempotent, a second call while already serving is a no-op.
        """
        if self._serve_thread is not None:
            return

        _configure_ephemeral_prefect()
        limit = concurrency_limit()
        run_limit = run_concurrency_limit()

        self._serve_thread = _start_serve_thread(
            all_deployments, limit, "prefect-serve"
        )
        self._run_serve_thread = _start_serve_thread(
            run_deployments, run_limit, "prefect-serve-runs"
        )
        logger.info(
            "Local Prefect serve loops started, concurrency %d (tasks) / %d (runs)",
            limit,
            run_limit,
        )
