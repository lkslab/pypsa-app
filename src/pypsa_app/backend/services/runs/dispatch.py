"""Dispatching a new run onto the one run flow, local or HPC alike.

Mirrors ``tasks/dispatch.py``'s ``queue_task``: submit, then insert a row keyed
on the flow run's own id rather than waiting on it to report back. The flow
loads its row itself (see ``tasks/run_flow.py``), so the API never races the
flow for who creates the row first.

Every backend goes through the same deployment: the flow resolves its own
``ComputeBackend`` from the row (in-process for local, over ssh for ``slurm-ssh``)
and does the create/monitor/finalize itself, instead of the route talking to
a compute backend directly. That is why a submission failure is never raised
here — it surfaces as a FAILED/CRASHED run once the flow gets to it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import httpx
from prefect.deployments.flow_runs import arun_deployment
from prefect.exceptions import ObjectNotFound
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import TaskBackendUnavailableError
from pypsa_app.backend.kernel.workdir import (
    WorkflowNotReadyError,
    has_workflow,
    read_workflow_layout,
)
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus
from pypsa_app.backend.services.runs.access import (
    RunRequestError,
    get_user_backends,
    select_backend,
)
from pypsa_app.backend.services.runs.callback import check_callback_domain
from pypsa_app.backend.services.runs.config_snapshot import run_config_snapshot
from pypsa_app.backend.tasks.dispatch import RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.run_flow import ADOPT_FLOW_NAME, RUN_FLOW_NAME
from runner.snakemake_args import SnakemakeArgsError, parse, parse_client_args

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.schemas.run import RunKind
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)

# What a run brings back to the hub when it names no `pull` of its own: the
# outputs and logs the hub reads afterwards, never the inputs and
# intermediates (`data/`, `resources/`) a cluster keeps for its next run.
# Root-anchored rsync patterns. `["**"]` asks for everything.
DEFAULT_PULL: tuple[str, ...] = ("/results/**", "/logs/**")


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
    # True when the app itself composed ``snakemake_args`` (the bundle
    # service's model profile): the reserved tier is the app's own to set
    # there, while the denied tier still refuses. Client routes never set it.
    trusted_args: bool = False
    pull: list[str] | None = None
    # Appended to the layout file's `pull` when it declares one (bundle verify paths).
    pull_extra: tuple[str, ...] = ()
    callback_url: str | None = None
    agent_session_id: uuid.UUID | None = None
    kind: RunKind = "study"


def resolve_run_target(
    db: Session,
    *,
    user: User,
    project: Project,
    registry: BackendRegistry,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
) -> tuple[ComputeBackendRow, str]:
    """Resolve the backend and workflow string a run executes with.

    One resolver for both creation routes (human and agent), so backend
    selection and workflow-readiness rules apply identically everywhere,
    down to the error details. Returns the workflow as ``project.path`` for a
    registered project (its own checkout, run in place) or
    ``project.workflow_url`` for a provisioned one (its cloned workflow).
    The human route picks a backend by id, the assistant by name.
    """
    backend = select_backend(
        get_user_backends(user, db), backend_id=backend_id, name=backend_name
    )

    # An active row with no registered adapter (e.g. slurm-ssh, #120) still
    # lists and selects, so this must refuse it before any project check or
    # row insert, not leave it to fail later inside the flow.
    registry.require_backend(backend.id)

    if project.path is not None:
        if not has_workflow(project):
            raise RunRequestError(409, f"project directory unavailable: {project.path}")
        return backend, project.path

    if project.workflow_url is None or not has_workflow(project):
        raise WorkflowNotReadyError
    return backend, project.workflow_url


def _insert_run(
    db: Session,
    *,
    flow_run_id: uuid.UUID,
    project: Project,
    backend: ComputeBackendRow,
    params: RunCreateParams,
    config_snapshot: str | None,
    keep: list[str],
) -> Run:
    """Blocking insert of the row the flow will load by its own id.

    Pinned at creation: ``QUEUED``, whichever backend this runs on. The flow
    writes everything else.
    """
    run = Run(
        id=flow_run_id,
        backend_id=backend.id,
        project_id=project.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.configfile,
        snakemake_args=params.snakemake_args,
        pull=params.pull,
        keep=keep,
        callback_url=params.callback_url,
        config_snapshot=config_snapshot,
        status=RunStatus.QUEUED,
        kind=params.kind,
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["backend", "agent_session"])
    return run


async def dispatch_run(
    db: Session,
    *,
    user: User,
    project: Project,
    backend: ComputeBackendRow,
    params: RunCreateParams,
) -> Run:
    """Submit the run flow for ``backend`` and insert the row it will load by its id."""
    # First, so a denied or malformed flag refuses before any side effect.
    validate = parse if params.trusted_args else parse_client_args
    try:
        validate(params.snakemake_args)
    except SnakemakeArgsError as e:
        raise RunRequestError(422, str(e)) from e
    check_callback_domain(params.callback_url)
    # Read before any flow run exists, so a malformed file refuses the create.
    layout = await run_in_threadpool(read_workflow_layout, project)
    pull = params.pull
    if pull is None and layout is not None and layout.pull is not None:
        pull = [*layout.pull, *params.pull_extra]
    keep = layout.keep if layout is not None else []

    # Captured before submission: the flow's own _load_spec retries for the
    # committed row for only ~5s, and the snapshot fetch can itself take up to
    # 5s, so fetching it after the flow is already running risks losing that
    # race and stranding the row QUEUED forever. Blocking (sync httpx, disk
    # reads), so it runs off the event loop.
    config_snapshot = await run_in_threadpool(
        run_config_snapshot,
        project,
        params.workflow,
        params.configfile,
        project.workflow_sha,
    )

    try:
        flow_run = await arun_deployment(
            f"{RUN_FLOW_NAME}/{RUN_DEPLOYMENT_NAME}", timeout=0
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        # Two startup windows, both retryable rather than a 500: the serve loop
        # registers its deployments asynchronously (no deployment yet), and in
        # local mode the ephemeral Prefect API comes up behind the HTTP server
        # (nothing listening yet).
        msg = "Run backend is starting up"
        raise TaskBackendUnavailableError(msg) from e

    run = await run_in_threadpool(
        _insert_run,
        db,
        flow_run_id=flow_run.id,
        project=project,
        backend=backend,
        params=replace(params, pull=pull),
        config_snapshot=config_snapshot,
        keep=keep,
    )

    logger.info(
        "Run dispatched",
        extra={"run_id": str(run.id), "user": user.username},
    )
    return run


async def dispatch_adoption(run_id: uuid.UUID) -> None:
    """Submit the adoption flow for a RUNNING row whose own flow died.

    Parameterized on the run id (the run's own flow-run id is taken, Prefect
    will not mint it twice). Raises ``TaskBackendUnavailableError`` on the
    same two startup windows as ``dispatch_run``, so the reconcile poller
    leaves the row for its next pass instead of crashing it.
    """
    try:
        await arun_deployment(
            f"{ADOPT_FLOW_NAME}/{RUN_DEPLOYMENT_NAME}",
            parameters={"run_id": run_id},
            timeout=0,
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        msg = "Run backend is starting up"
        raise TaskBackendUnavailableError(msg) from e


__all__ = [
    "RunCreateParams",
    "dispatch_adoption",
    "dispatch_run",
    "resolve_run_target",
]
