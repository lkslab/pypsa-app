"""The workflow clone, the ground truth a project's runs execute from.

The git checkout inside the project workdir is the source of truth, the project row only
caches what was observed from it (`workflow_url` from `origin`, `workflow_sha` from
`HEAD`). A second clone on a populated dir is a no-op. Status is derived from disk, the
open `clone` job and the project's last clone error.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, ErrorCode, UnprocessableError
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.networks.reconcile import reconcile
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workflows.profile import profile_for_url
from pypsa_app.backend.workflows.selection import (
    default_workflow_url,
    resolve_workflow_selection,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)


class WorkflowReadyError(ConflictError):
    """A clone was requested for a project whose workflow is already ready."""

    code = ErrorCode.WORKFLOW_READY

    def __init__(self) -> None:
        super().__init__("project already has a workflow")


def clone_workflow(project_id: uuid.UUID) -> str:
    """Clone a project's workflow into its workdir, returning HEAD's sha.

    The request is read off the project row (`workflow_url`, `workflow_ref`). Runs in a
    worker, its job sharing the project's group key with the project's runs.
    Idempotent, an existing `.git` dir is read and never recloned into. Raises
    `UnprocessableError` on a clone failure.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            msg = f"project {project_id} not found"
            raise ValueError(msg)
        if project.workflow_url is None:
            msg = f"project {project_id} has no workflow url to clone"
            raise ValueError(msg)
        url = project.workflow_url
        ref = project.workflow_ref
        dest = workdir_paths.project_dir(project)

    if workdir_paths.is_checkout(dest):
        sha = workdir_git.head_sha_at(dest)
        if sha is not None:
            with new_session() as db:
                project = db.get(Project, project_id)
                if project is None:
                    msg = f"project {project_id} not found"
                    raise ValueError(msg)
                if project.workflow_sha is None or project.workflow_url is None:
                    # A checkout that landed but was never recorded (a worker crash,
                    # or a pre-fix row) is repaired here.
                    project.workflow_url = workdir_git.origin_url(dest) or url
                    project.workflow_sha = sha
                    db.commit()
            return sha

    if not workdir_paths.dir_holds_only_app_dir(dest):
        msg = "project directory already contains files"
        raise ConflictError(msg)

    workdir_git.clone_repo(url, dest, ref)
    workdir_paths.exclude_app_dir(dest)
    workdir_paths.ensure_app_dir(project)

    sha = workdir_git.head_sha_at(dest)
    if sha is None:
        msg = f"clone of {url} produced no commit sha"
        raise UnprocessableError(msg)

    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            msg = f"project {project_id} not found"
            raise ValueError(msg)
        project.workflow_url = workdir_git.origin_url(dest) or url
        project.workflow_sha = sha
        db.commit()
        db.refresh(project)
        db.expunge(project)
    _convert_checkout(project)
    return sha


def _convert_checkout(project: Project) -> None:
    """Convert the network files a fresh checkout brought, never failing the clone."""
    try:
        reconcile(project, quiet=True)
    except Exception:
        logger.warning(
            "Converting networks after clone failed",
            extra={"project_id": str(project.id)},
            exc_info=True,
        )


CloneState = Literal["absent", "cloning", "ready", "failed"]


def clone_state(db: Session, project: Project) -> tuple[CloneState, str | None]:
    """The project's workflow-clone state and error: `ready` on disk, else `cloning`
    for an open `clone` job, `failed` for a recorded error, else `absent`.
    """
    if workdir_paths.has_workflow(project):
        return "ready", None
    if jobs.open_job(db, "clone", project.id) is not None:
        return "cloning", None
    if project.workflow_error is not None:
        return "failed", project.workflow_error
    return "absent", None


async def workflow_status(db: Session, project: Project) -> WorkflowStatusResponse:
    """The project's workflow status, `clone_state` plus the branch when ready."""
    state, error = await run_in_threadpool(clone_state, db, project)
    branch = None
    if state == "ready":
        # An unborn HEAD (a registered project's bare `git init` dir) or a
        # checkout damaged on disk after the row was written both raise
        # here; either way there's no branch to report.
        try:
            branch = await run_in_threadpool(workdir_git.current_branch, project)
        except UnprocessableError:
            branch = None
    return WorkflowStatusResponse(
        status=state,
        error=error,
        workflow_url=project.workflow_url,
        workflow_sha=project.workflow_sha if state == "ready" else None,
        branch=branch,
    )


def effective_profile(project: Project) -> WorkflowProfile | None:
    """The profile governing `project`: its clone's, else the default workflow's.

    `workflow_url` is set when the clone is enqueued, so before a checkout lands the
    profile is the requested url's.
    """
    return profile_for_url(project.workflow_url or default_workflow_url())


async def prepare_workflow_clone(
    db: Session, project: Project, workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """Validate a workflow-clone request, resolving it to a (url, ref) pair.

    A registered project, a ready workflow and a clone in progress all refuse, with
    a code the agent branches on (`WORKFLOW_READY`, `WORKFLOW_NOT_READY`).
    """
    if project.path is not None:
        msg = "registered projects use their own checkout"
        raise ConflictError(msg)
    info = await workflow_status(db, project)
    if info.status == "ready":
        raise WorkflowReadyError
    if info.status == "cloning":
        msg = "workflow clone already running"
        raise workdir_paths.WorkflowNotReadyError(msg)
    return resolve_workflow_selection(workflow, ref)


async def clone_project_workflow(
    db: Session, access: Access, workflow: str | None, ref: str | None
) -> WorkflowStatusResponse:
    """Record a workflow-clone request on the project and open its `clone` job.

    `uq_jobs_ref_open` refuses a second open clone, as `WORKFLOW_NOT_READY`.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    url, ref = await prepare_workflow_clone(db, project, workflow, ref)

    def _enqueue() -> None:
        project.workflow_url = url
        project.workflow_ref = ref
        project.workflow_error = None
        jobs.enqueue(db, "clone", project.id, group_key=f"project:{project.id}")
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            msg = "workflow clone already running"
            raise workdir_paths.WorkflowNotReadyError(msg) from None

    await run_in_threadpool(_enqueue)
    return WorkflowStatusResponse(
        status="cloning",
        error=None,
        workflow_url=url,
        workflow_sha=None,
        branch=None,
    )
