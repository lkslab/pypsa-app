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
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from prefect import serve
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import DeploymentFilter, DeploymentFilterName
from prefect.context import refresh_global_settings_context
from prefect.deployments.runner import RunnerDeployment
from prefect.flows import Flow

from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.dispatch import DEPLOYMENT_NAME, RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.flows import (
    clone_workflow_flow,
    convert_network_flow,
    upload_network_flow,
    upload_network_from_url_flow,
)
from pypsa_app.backend.tasks.run_flow import adopt_run_flow, run_workflow_flow

if TYPE_CHECKING:
    from pypsa_app.backend.observability.health import Check

logger = logging.getLogger(__name__)

WORKER_STALE_AFTER = timedelta(seconds=60)

SERVED_FLOWS: tuple[Flow[Any, Any], ...] = (
    clone_workflow_flow,
    convert_network_flow,
    upload_network_flow,
    upload_network_from_url_flow,
)

RUN_SERVED_FLOWS: tuple[Flow[Any, Any], ...] = (run_workflow_flow, adopt_run_flow)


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
        limit = settings.worker_concurrency
        run_limit = settings.run_concurrency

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


# The probes import the check builders inside `check`: `health` still imports
# this module for the legacy `_check_worker`, and a top-level import back would
# be a cycle. The imports move to the top with that legacy code.


class PrefectProbe:
    name = "prefect"

    async def check(self) -> "Check":
        from pypsa_app.backend.observability.health import (  # noqa: PLC0415 -- cycle through legacy health imports, hoisted in Task 2
            PROBE_TIMEOUT,
            healthy,
            unhealthy,
        )

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{settings.prefect_api_url}/health", timeout=PROBE_TIMEOUT
                )
        except httpx.HTTPError as exc:
            return unhealthy(str(exc))
        if response.is_success:
            return healthy()
        return unhealthy(f"HTTP {response.status_code}")


class LocalWorkerProbe:
    name = "worker"

    def __init__(self, local_prefect: LocalPrefect) -> None:
        self._local_prefect = local_prefect

    async def check(self) -> "Check":
        from pypsa_app.backend.observability.health import (  # noqa: PLC0415 -- cycle through legacy health imports, hoisted in Task 2
            healthy,
            unhealthy,
        )

        if self._local_prefect.is_serving:
            return healthy()
        return unhealthy("serve threads not running")


class ServerWorkerProbe:
    """At least one fresh `last_polled` on the run deployment.

    A server-mode run finishes in the worker process, so the only honest way
    to know the worker is alive is to ask Prefect. The time budget is the
    caller's.
    """

    name = "worker"

    async def check(self) -> "Check":
        from pypsa_app.backend.observability.health import (  # noqa: PLC0415 -- cycle through legacy health imports, hoisted in Task 2
            healthy,
            unhealthy,
        )

        try:
            async with get_client() as client:
                deployments = await client.read_deployments(
                    deployment_filter=DeploymentFilter(
                        name=DeploymentFilterName(any_=[RUN_DEPLOYMENT_NAME])
                    )
                )
        except Exception as exc:
            logger.debug("Worker health probe failed", exc_info=True)
            return unhealthy(str(exc))

        now = datetime.now(UTC)
        ages = [
            now
            - (
                d.last_polled
                if d.last_polled.tzinfo
                else d.last_polled.replace(tzinfo=UTC)
            )
            for d in deployments
            if d.last_polled is not None
        ]
        if not ages:
            return unhealthy("no worker deployment found")

        freshest = min(ages)
        detail = f"last polled {int(freshest.total_seconds())}s ago"
        return healthy(detail) if freshest <= WORKER_STALE_AFTER else unhealthy(detail)
