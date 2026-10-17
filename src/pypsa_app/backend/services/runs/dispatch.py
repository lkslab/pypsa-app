"""Dispatching a new run: a QUEUED row and its job, local or HPC alike.

The row and its ``run`` job are inserted in one commit, keyed on the project so
a project's runs (and its clone) never overlap. A worker claims the job and
``tasks/run_job.py`` loads the row by id, resolves the ``ComputeBackend`` and
does the create/monitor/finalize itself, so a submission failure is never
raised here: it surfaces as a FAILED/CRASHED run once the job gets to it.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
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
from runner.snakemake_args import SnakemakeArgsError, parse_client_args

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.schemas.run import RunKind
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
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
    # row insert, not leave it to fail later inside the run job.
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
    project: Project,
    backend: ComputeBackendRow,
    params: RunCreateParams,
    config_snapshot: str | None,
    keep: list[str],
) -> Run:
    """Blocking insert of the QUEUED row and the job that will execute it.

    Pinned at creation: ``QUEUED``, whichever backend this runs on. The run
    job writes everything else.
    """
    run = Run(
        id=uuid.uuid4(),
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
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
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
    """Insert the run row and its job for ``backend`` in one commit."""
    # First, so a denied or malformed flag refuses before any side effect.
    try:
        parse_client_args(params.snakemake_args)
    except SnakemakeArgsError as e:
        raise RunRequestError(422, str(e)) from e
    check_callback_domain(params.callback_url)
    # Read before the row exists, so a malformed file refuses the create.
    layout = await run_in_threadpool(read_workflow_layout, project)
    pull = params.pull
    if pull is None and layout is not None and layout.pull is not None:
        pull = [*layout.pull, *params.pull_extra]
    keep = layout.keep if layout is not None else []

    # Captured at dispatch so the job executes against what the user submitted.
    # Blocking (sync httpx, disk reads), so it runs off the event loop.
    config_snapshot = await run_in_threadpool(
        run_config_snapshot,
        project,
        params.workflow,
        params.configfile,
        project.workflow_sha,
    )

    run = await run_in_threadpool(
        _insert_run,
        db,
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


__all__ = [
    "RunCreateParams",
    "dispatch_run",
    "resolve_run_target",
]
