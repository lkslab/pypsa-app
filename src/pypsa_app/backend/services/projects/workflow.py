"""The workflow clone, the ground truth a project's runs execute from.

The git checkout inside the project workdir is the source of truth. The
project row only caches what was observed from it (`workflow_url` from
`origin`, `workflow_sha` from `HEAD`), written once the clone lands or at
local registration. No pin, no request-time state, a second clone attempt on
a populated dir is a no-op, and status is derived from disk plus the latest
tagged Prefect flow run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterTags
from prefect.client.schemas.sorting import FlowRunSort
from prefect.exceptions import ObjectNotFound
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError, ErrorCode
from pypsa_app.backend.kernel import workdir as project_workdir
from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.services.networks.store import convert_due
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.services.runs.limits import (
    acquire_run_slots,
    ensure_run_limits_sync,
    hold_lease,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url
from pypsa_app.backend.workflows.profile import (
    get_profile,
    profile_for_url,
    supported_ids,
)

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.schemas.task import TaskStatusResponse
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)

# Tags a workflow-clone flow run carries, so status polling can find the
# latest one for a project without the app tracking its task id anywhere.
WORKFLOW_CLONE_TAG = "workflow-clone"


def project_tag(project_id: uuid.UUID) -> str:
    """The tag naming a project's own flow runs, `workflow-clone`'s partner."""
    return f"project:{project_id}"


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
    to the caller (the flow's own `_execute` records it in the task result).
    """
    ensure_run_limits_sync(project_id=project_id)
    lease_id = acquire_run_slots(project_id, vm=False, on_wait=lambda: None)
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


WorkflowStatus = Literal["absent", "cloning", "ready", "failed"]


@dataclass(frozen=True)
class WorkflowStatusInfo:
    """A project's workflow status, as `GET .../workflow` reports it."""

    status: WorkflowStatus
    error: str | None
    workflow_url: str | None
    workflow_sha: str | None
    branch: str | None


async def workflow_status(project: Project) -> WorkflowStatusInfo:
    """The project's workflow status, from disk first, else the latest
    tagged flow run.

    `ready` once `has_workflow` holds, so a mid-clone provisioned checkout
    (`git init` landed, sha not yet recorded) reads as `cloning` instead.
    Otherwise the newest flow run tagged both `workflow-clone` and this
    project's own tag decides it. Scheduled or running maps to `cloning`, a
    failed or revoked run to `failed` with its error, a completed run whose
    own result reports an error to `failed` with that message, a completed
    run reporting success to `absent` (disk disagrees, so a later clone will
    re-populate), and no matching run at all to `absent`. Prefect being
    unreachable also reports `absent`, logged
    at debug rather than surfaced to the caller.
    """
    if project_workdir.has_workflow(project):
        # An unborn HEAD (a registered project's bare `git init` dir) or a
        # checkout damaged on disk after the row was written both raise
        # here; either way there's no branch to report.
        try:
            branch = await run_in_threadpool(workdir_git.current_branch, project)
        except GitError:
            branch = None
        return WorkflowStatusInfo(
            status="ready",
            error=None,
            workflow_url=project.workflow_url,
            workflow_sha=project.workflow_sha,
            branch=branch,
        )

    # Imported lazily, tasks/__init__.py pulls in tasks.flows, which pulls in
    # services.agent.turn_spec for default_workflow_url, which would otherwise
    # cycle straight back here at module-import time.
    from pypsa_app.backend.tasks.dispatch import status_from_flow_run  # noqa: PLC0415

    try:
        async with get_client() as client:
            flow_runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(
                    tags=FlowRunFilterTags(
                        all_=[WORKFLOW_CLONE_TAG, project_tag(project.id)]
                    )
                ),
                sort=FlowRunSort.EXPECTED_START_TIME_DESC,
                limit=1,
            )
    except (httpx.ConnectError, ObjectNotFound):
        logger.debug("Prefect unreachable while reading workflow status", exc_info=True)
        return _absent(project)

    if not flow_runs:
        return _absent(project)

    flow_run = flow_runs[0]
    task_status = await status_from_flow_run(str(flow_run.id), flow_run)
    return _from_task_status(project, task_status)


def _from_task_status(
    project: Project, task_status: TaskStatusResponse
) -> WorkflowStatusInfo:
    """Map one task-status poll's result onto a workflow status."""
    if task_status.state in ("PENDING", "PROGRESS"):
        return WorkflowStatusInfo(
            status="cloning",
            error=None,
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )
    if task_status.state in ("FAILURE", "REVOKED"):
        return WorkflowStatusInfo(
            status="failed",
            error=task_status.error,
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )
    # SUCCESS. The flow's own result envelope carries "error" on a caught
    # exception (see tasks.flows._execute), even though the Prefect state
    # itself is COMPLETED.
    result = task_status.result
    if isinstance(result, dict) and result.get("status") == "error":
        return WorkflowStatusInfo(
            status="failed",
            error=result.get("error"),
            workflow_url=project.workflow_url,
            workflow_sha=None,
            branch=None,
        )
    return _absent(project)


def _absent(project: Project) -> WorkflowStatusInfo:
    return WorkflowStatusInfo(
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
    project: Project, workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """Validate a workflow-clone request, resolving it to a (url, ref) pair.

    The one choke point both the project route and the agent back channel
    call through, so the status check and both 409 refusals live in one
    place. A registered project (`project.path` set) refuses outright, since
    it runs its own checkout in place and never gets an app-managed clone.
    A ready workflow and a clone in progress refuse with a code the agent
    branches on (`WORKFLOW_READY`, `WORKFLOW_NOT_READY`). The caller still
    submits `clone_workflow_flow` itself through `queue_task` (tagged
    `WORKFLOW_CLONE_TAG`/`project_tag`): pulling `tasks.flows` in
    here would import `services.networks`/`services.runs` transitively,
    which `services.projects` is not allowed to depend on.
    """
    if project.path is not None:
        raise WorkflowRequestError(409, "registered projects use their own checkout")
    info = await workflow_status(project)
    if info.status == "ready":
        raise WorkflowReadyError
    if info.status == "cloning":
        msg = "workflow clone already running"
        raise project_workdir.WorkflowNotReadyError(msg)
    return resolve_workflow_selection(workflow, ref)
