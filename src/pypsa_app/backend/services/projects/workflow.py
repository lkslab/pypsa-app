"""The workflow clone, the ground truth a project's runs execute from.

The git checkout inside the project workdir is the source of truth. The
project row only caches what was observed from it (`workflow_url` from
`origin`, `workflow_sha` from `HEAD`), written once the clone lands or at
local registration. No pin, no request-time state, a second clone attempt on
a populated dir is a no-op, and status is derived from disk plus the project's
latest clone task.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError, ErrorCode
from pypsa_app.backend.kernel import workdir as project_workdir
from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.networks.store import convert_due
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.services.runs.limits import (
    acquire_run_slots,
    ensure_run_limits_sync,
    hold_lease,
)
from pypsa_app.backend.services.tasks.queue import latest_task, task_status
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url
from pypsa_app.backend.workflows.profile import (
    get_profile,
    profile_for_url,
    supported_ids,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.task import TaskStatusResponse
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)


class WorkflowRequestError(DomainError):
    """Rejected workflow request."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class WorkflowReadyError(DomainError):
    """A clone was requested for a project whose workflow is already ready."""

    status_code = 409
    code = ErrorCode.WORKFLOW_READY

    def __init__(self) -> None:
        super().__init__("project already has a workflow")


def clone_workflow(project_id: uuid.UUID, url: str, ref: str | None) -> str:
    """Clone a project's workflow into its workdir, returning HEAD's sha.

    Runs in a worker with its own DB sessions. Holds the project's run slot
    for the length of the clone, so a run and a clone never touch the workdir
    at once. Idempotent, an existing `.git` dir is read, never recloned into,
    so a second call (a retry, or a race that lost) is a no-op returning the
    checkout already there. Raises GitError on a clone failure, propagated
    to the caller (`execute_task` records it on the task row).
    """
    ensure_run_limits_sync(project_id)
    lease_id = acquire_run_slots(project_id, on_wait=lambda: None)
    with hold_lease(lease_id):
        with new_session() as db:
            project = db.get(Project, project_id)
            if project is None:
                msg = f"project {project_id} not found"
                raise ValueError(msg)
            dest = project_workdir.project_dir(project)

        if project_workdir.is_checkout(dest):
            sha = workdir_git.head_sha_at(dest)
            if sha is not None:
                with new_session() as db:
                    project = db.get(Project, project_id)
                    if project is None:
                        msg = f"project {project_id} not found"
                        raise ValueError(msg)
                    if project.workflow_sha is None or project.workflow_url is None:
                        # A checkout that landed but never got recorded (a
                        # worker crash between the clone and its own write,
                        # or a pre-fix row): repair it here so the next
                        # status read sees `ready` instead of stalling.
                        project.workflow_url = workdir_git.origin_url(dest) or url
                        project.workflow_sha = sha
                        db.commit()
                return sha

        if not project_workdir.dir_holds_only_app_dir(dest):
            raise WorkflowRequestError(409, "project directory already contains files")

        workdir_git.clone_repo(url, dest, ref)
        project_workdir.exclude_app_dir(dest)
        project_workdir.ensure_app_dir(project)

        sha = workdir_git.head_sha_at(dest)
        if sha is None:
            msg = f"clone of {url} produced no commit sha"
            raise GitError(msg)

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
        convert_due(project)
    except Exception:
        logger.warning(
            "Converting networks after clone failed",
            extra={"project_id": str(project.id)},
            exc_info=True,
        )


async def workflow_status(db: Session, project: Project) -> WorkflowStatusResponse:
    """The project's workflow status, from disk first, else the latest clone task.

    `ready` once `has_workflow` holds, so a mid-clone provisioned checkout
    (`git init` landed, sha not yet recorded) reads as `cloning` instead.
    Otherwise the project's newest clone task decides it. Queued or running
    maps to `cloning`, a failed or cancelled task to `failed` with its error,
    a succeeded one to `absent` (disk disagrees, so a later clone will
    re-populate), and no clone task at all to `absent`.
    """
    if project_workdir.has_workflow(project):
        # An unborn HEAD (a registered project's bare `git init` dir) or a
        # checkout damaged on disk after the row was written both raise
        # here; either way there's no branch to report.
        try:
            branch = await run_in_threadpool(workdir_git.current_branch, project)
        except GitError:
            branch = None
        return WorkflowStatusResponse(
            status="ready",
            error=None,
            workflow_url=project.workflow_url,
            workflow_sha=project.workflow_sha,
            branch=branch,
        )

    task = await run_in_threadpool(latest_task, db, kind="clone", project_id=project.id)
    if task is None:
        return _absent(project)
    return _from_task_status(project, task_status(task))


def _from_task_status(
    project: Project, task_status: TaskStatusResponse
) -> WorkflowStatusResponse:
    """Map one task-status poll's result onto a workflow status."""
    if task_status.state in ("PENDING", "PROGRESS"):
        return WorkflowStatusResponse(
            status="cloning",
            error=None,
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )
    if task_status.state in ("FAILURE", "REVOKED"):
        return WorkflowStatusResponse(
            status="failed",
            error=task_status.error,
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )
    # SUCCESS while the disk shows no workflow: a later clone re-populates.
    return _absent(project)


def _absent(project: Project) -> WorkflowStatusResponse:
    return WorkflowStatusResponse(
        status="absent",
        error=None,
        workflow_url=project.workflow_url,
        workflow_sha=None,
        branch=None,
    )


def resolve_workflow_selection(
    workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """The (url, ref) a `workflow`/`ref` request pair resolves to.

    The one choke point every clone path routes through, so the project
    route, the agent back-channel and local registration all validate
    identically. `default_workflow_ref` only applies to a raw URL that reached
    here via the default substitution, never to a catalog id or a
    caller-supplied URL. Anything unresolvable raises `WorkflowRequestError`
    (422).
    """
    selection = workflow
    from_default = False
    if not selection:
        selection = settings.default_workflow
        from_default = True

    profile = get_profile(selection)
    if profile is not None:
        return profile.repo_url, ref if ref is not None else profile.pinned_ref

    if is_http_git_url(selection):
        if ref is not None:
            return selection, ref
        return selection, settings.default_workflow_ref if from_default else None

    msg = (
        f"unknown workflow {selection!r}: expected one of {supported_ids()} "
        "or an http(s) git URL"
    )
    raise WorkflowRequestError(422, msg)


def default_workflow_url() -> str:
    """The url `settings.default_workflow` resolves to."""
    return resolve_workflow_selection(None, None)[0]


def effective_profile(project: Project) -> WorkflowProfile | None:
    """The profile governing `project`: its clone's, else the default workflow's.

    A provisioned project has no `workflow_url` before `clone_workflow`, so
    the default workflow's profile stands in, the same fallback the turn
    request applies.
    """
    return profile_for_url(project.workflow_url or default_workflow_url())


async def prepare_workflow_clone(
    db: Session, project: Project, workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """Validate a workflow-clone request, resolving it to a (url, ref) pair.

    The one choke point both the project route and the agent back channel
    call through, so the status check and both 409 refusals live in one
    place. A registered project (`project.path` set) refuses outright, since
    it runs its own checkout in place and never gets an app-managed clone.
    A ready workflow and a clone in progress refuse with a code the agent
    branches on (`WORKFLOW_READY`, `WORKFLOW_NOT_READY`). The caller submits
    the `clone` task itself through `queue_task`.
    """
    if project.path is not None:
        raise WorkflowRequestError(409, "registered projects use their own checkout")
    info = await workflow_status(db, project)
    if info.status == "ready":
        raise WorkflowReadyError
    if info.status == "cloning":
        msg = "workflow clone already running"
        raise project_workdir.WorkflowNotReadyError(msg)
    return resolve_workflow_selection(workflow, ref)
