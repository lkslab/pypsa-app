"""Dispatching a new run: a QUEUED row and its job, local or HPC alike.

The row and its ``run`` job are inserted in one commit, keyed on the project so a
project's runs and clone never overlap. A submission failure surfaces as a FAILED or
CRASHED run once the job executes, never here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import (
    ConflictError,
    PublishPendingError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.metering import admit, run_meter
from pypsa_app.backend.services.projects.publish import ensure_current
from pypsa_app.backend.services.runs.access import (
    get_user_backends,
    select_backend,
)
from pypsa_app.backend.services.runs.callback import check_callback_domain
from pypsa_app.backend.services.runs.compute import resolve_backend
from pypsa_app.backend.services.runs.config_snapshot import capture_config_snapshot
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError, has_workflow
from pypsa_app.backend.workdir.tree import read_workflow_layout
from runner.snakemake_args import SnakemakeArgsError, parse_client_args

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import StudyRun, User
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
    pull: list[str] | None = None
    # Appended to the layout file's `pull` when it declares one (study verify paths).
    pull_extra: tuple[str, ...] = ()
    callback_url: str | None = None
    agent_session_id: uuid.UUID | None = None
    # A pre-minted id, for a caller that writes files keyed by it before dispatch.
    run_id: uuid.UUID | None = None
    # Inserted in the run's own commit, so a run never exists without its row.
    study_run: StudyRun | None = None


def refuse_unpublished(db: Session, project: Project) -> None:
    """Refuse while an earlier run's changes are not in the bucket yet."""
    unpublished = db.scalar(
        select(Run.id)
        .where(Run.project_id == project.id, Run.published.is_(False))
        .order_by(Run.created_at)
        .limit(1)
    )
    if unpublished is not None:
        msg = "an earlier run's changes are not published yet, try again shortly"
        raise PublishPendingError(msg, unpublished)


def resolve_run_target(
    db: Session,
    *,
    access: Access,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
) -> tuple[ComputeBackendRow, str]:
    """Resolve the backend and workflow string a run executes with.

    One resolver for both creation routes (human and agent), so backend
    selection and workflow-readiness rules apply identically everywhere,
    down to the error details. Returns the workflow as ``project.path`` for a
    registered project (its own checkout, run in place) or
    ``project.workflow_url`` for a provisioned one (its cloned workflow).
    The human route picks a backend by id, the assistant by name. The EDITOR
    gate runs first, so a viewer is refused before any 409 or 422.
    """
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    refuse_unpublished(db, project)
    backend = select_backend(
        get_user_backends(user, db), backend_id=backend_id, name=backend_name
    )

    # An inactive or unbuildable row still selects, so refuse it before any row insert.
    resolve_backend(backend)

    if project.path is not None:
        if not has_workflow(project):
            msg = f"project directory unavailable: {project.path}"
            raise ConflictError(msg)
        return backend, project.path

    # A snapshot is the source of truth, so a cold workdir is rebuilt before the run.
    restorable = (
        project.snapshot_version is not None and project.workflow_sha is not None
    )
    if project.workflow_url is None or not (restorable or has_workflow(project)):
        raise WorkflowNotReadyError
    return backend, project.workflow_url


def _insert_run(
    db: Session,
    *,
    user: User,
    project: Project,
    backend: ComputeBackendRow,
    params: RunCreateParams,
    config_snapshot: str | None,
    keep: list[str],
) -> Run:
    """Blocking insert of the QUEUED row and its job, refusing while unpublished under
    the project row lock."""
    db.scalar(select(Project.id).where(Project.id == project.id).with_for_update())
    try:
        refuse_unpublished(db, project)
    except PublishPendingError:
        db.rollback()
        raise
    run = Run(
        id=params.run_id or uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        user_id=user.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.configfile,
        snakemake_args=params.snakemake_args,
        pull=params.pull,
        keep=keep,
        callback_url=params.callback_url,
        config_snapshot=config_snapshot,
        status=RunStatus.QUEUED,
        study_id=params.study_run.study_id if params.study_run else None,
    )
    db.add(run)
    if params.study_run is not None:
        db.add(params.study_run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run, ["backend", "agent_session"])
    return run


async def dispatch_run(
    db: Session,
    *,
    access: Access,
    backend: ComputeBackendRow,
    params: RunCreateParams,
) -> Run:
    """Insert the run row and its job for ``backend`` in one commit."""
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    await run_in_threadpool(admit, db, user, run_meter(backend))
    # Before any other side effect, so a malformed flag refuses cleanly.
    try:
        parse_client_args(params.snakemake_args)
    except SnakemakeArgsError as e:
        raise UnprocessableError(str(e)) from e
    check_callback_domain(params.callback_url)
    # The layout and config snapshot below read the workdir, which may be cold.
    if not has_workflow(project):
        try:
            await run_in_threadpool(ensure_current, project.id)
        except Exception as exc:
            logger.exception(
                "Restoring the workdir failed", extra={"project_id": str(project.id)}
            )
            msg = "The project's workdir could not be restored, try again shortly."
            raise UnavailableError(msg) from exc
        # It may return without restoring, so the layout read below can be empty.
        if not has_workflow(project):
            raise WorkflowNotReadyError
    # Read before the row exists, so a malformed file refuses the create.
    layout = await run_in_threadpool(read_workflow_layout, project)
    pull = params.pull
    if pull is None and layout is not None and layout.pull is not None:
        pull = [*layout.pull, *params.pull_extra]
    keep = layout.keep if layout is not None else []

    # Captured at dispatch so the job executes against what the user submitted.
    config_snapshot = await run_in_threadpool(
        capture_config_snapshot,
        project,
        params.workflow,
        params.configfile,
        project.workflow_sha,
    )

    run = await run_in_threadpool(
        _insert_run,
        db,
        user=user,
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
