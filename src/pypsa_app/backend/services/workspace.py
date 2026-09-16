"""Ground-truth pin for a project's workflow clone.

The pin is the immutable commit the diff story measures against. It fills from
the first run's git_sha; this module supplies the lazy repair for projects that
predate that plumbing, reading the clone HEAD once and persisting it. It also
materializes a workspace up front, pinning the workflow url at request time
(before the clone even starts, so an agent sees a pinned project from the first
turn) and its resolved commit sha once the clone lands, so an agent can edit
files from the first turn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.services import project_workdir, workdir_git
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


class WorkspaceRequestError(DomainError):
    """Rejected workspace request."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def clone_workspace(project_id: uuid.UUID, workflow_url: str, ref: str | None) -> str:
    """Clone a project's workflow and pin its resolved commit SHA, returned.

    Runs in a worker with its own DB session. Idempotent-once: an existing sha
    is never overwritten, so a lost race leaves the first writer's pin intact and
    a second attempt is a no-op that returns the pin already in place. Raises
    GitError (git's own stderr) on a clone failure.

    `workflow_url`/`ref` are normally already pinned on the row by the route
    (`pin_workspace_workflow`, at request time) by the time this runs; this
    only fills whichever of the two is still unset and never overwrites a url
    that conflicts, so a sha is never published under a url nobody asked for.
    This function keeps sole ownership of `workflow_sha`.

    A concurrent call racing this one past the route's own pin check is not
    re-cloned into: an existing `.git` dir is treated as a clone already under
    way (or done) by that other writer, so this call only ever reads its state
    from here on.
    """
    # Short session, just the pre-clone existence check and early return.
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            msg = f"project {project_id} not found"
            raise ValueError(msg)
        if project.workflow_sha is not None:
            return project.workflow_sha
        dest = project_workdir.project_dir(project)

    # No session held while the clone runs, so a pooled connection is not pinned
    # for the length of this network operation.
    if not (dest / ".git").is_dir():
        if not project_workdir.dir_holds_only_app_dir(dest):
            raise WorkspaceRequestError(409, "project workspace already contains files")
        workdir_git.clone_repo(workflow_url, dest, ref)

    project_workdir.exclude_app_dir(dest)
    sha = workdir_git.head_sha_at(dest)
    if sha is None:
        msg = f"clone of {workflow_url} produced no commit sha"
        raise GitError(msg)

    # Short session again. Recheck in case another writer pinned while the clone ran, so
    # the first writer wins and this attempt leaves the pin untouched.
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            msg = f"project {project_id} not found"
            raise ValueError(msg)
        # The checkout exists now, so the app's own dir can be stamped into it.
        project_workdir.ensure_app_dir(project)
        if project.workflow_sha is not None:
            return project.workflow_sha
        if project.workflow_url is not None and project.workflow_url != workflow_url:
            # The pin on the row disagrees with what this clone was queued
            # for (it changed underneath us). Never publish a sha for a url
            # nobody asked for; the caller's own pin check should have kept
            # this from happening.
            msg = (
                "project is pinned to a different workflow than this clone "
                "was queued for"
            )
            raise WorkspaceRequestError(409, msg)
        project.workflow_url = workflow_url
        project.workflow_ref = project.workflow_ref or ref
        project.workflow_sha = sha
        project.workspace_error = None
        db.commit()
        return sha


WorkspaceStatus = Literal["absent", "pending", "ready", "failed"]


def workspace_status(project: Project) -> WorkspaceStatus:
    """Where the project's workflow clone stands.

    "ready" once the clone exists on disk. Otherwise "failed" when the last
    clone attempt recorded an error (`fail_workspace`), "pending" when a
    workflow is pinned but its clone has not landed yet (the request-time pin
    of `pin_workspace_workflow` marks a clone in flight), and "absent" for a
    project nothing was ever requested for.
    """
    if project_workdir.has_workflow_clone(project):
        return "ready"
    if project.workspace_error is not None:
        return "failed"
    if project.workflow_url is not None:
        return "pending"
    return "absent"


def ensure_ground_truth(db: Session, project: Project) -> str | None:
    """Return the project's pinned SHA, repairing it from the clone HEAD once.

    Returns the existing pin untouched when set. Repairs sha from the clone HEAD
    only when workflow_url is already set: the route pins that url up front
    (`pin_workspace_workflow`) before the clone even starts, and a clone made
    outside that path (e.g. `clone_workspace` called directly) fills it in
    itself once the checkout lands. Returns None with no write when the url is
    still missing, so this never publishes a sha with a None url.
    """
    if not project_workdir.has_workflow_clone(project):
        return project.workflow_sha
    # A clone made outside clone_workspace, e.g. by a run, never got its
    # identity file stamped, so stamp it here on first sighting.
    project_workdir.ensure_app_dir(project)
    if project.workflow_sha is not None:
        return project.workflow_sha
    if project.workflow_url is None:
        return None
    sha = workdir_git.head_sha(project)
    if sha is None:
        return None
    project.workflow_sha = sha
    db.commit()
    return sha


def resolve_workspace_workflow(
    project: Project, workflow: str | None, ref: str | None = None
) -> tuple[str, str | None]:
    """The workflow url to clone and the ref to check out, validated. 409 on
    a pin conflict, 422 on a bad url.

    Shared with the agent back-channel so both surfaces validate identically. A
    pinned project accepts a matching url and rejects a different one. An
    unpinned project falls back to the app's default workflow, trusted and
    skipping the url check, when none is passed, otherwise requires an http(s)
    url. The ref is the request's own; only the default-repo fallback with no
    ref takes `default_workflow_ref`, the commit the knowledge base describes.
    """
    if project.workflow_url is not None:
        if workflow and workflow != project.workflow_url:
            raise WorkspaceRequestError(
                409, "project is already pinned to a different workflow"
            )
        return project.workflow_url, ref
    if not workflow:
        return (
            settings.default_workflow_repo,
            ref or settings.default_workflow_ref or None,
        )
    if not is_http_git_url(workflow):
        raise WorkspaceRequestError(422, "workflow must be an http(s) git URL")
    return workflow, ref


def pin_workspace_workflow(
    db: Session, project: Project, workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """Resolve and pin the workflow to clone, before the clone even starts.

    Shared by the project route and the agent back-channel so both record the
    same pin at request time rather than leaving it to `clone_workspace` once
    the clone lands: the agent's project narration branches on `workflow_url`
    to tell a materializing clone apart from a genuinely unpinned project, so
    that field has to be true for the whole clone window, not just at the end
    of it. A no-op on an already-pinned project (`resolve_workspace_workflow`
    already validated or rejected the request); `clone_workspace` still owns
    `workflow_sha`.

    Returns the effective (url, ref) pin — the one just written, or the one
    already on the row — so a caller queues the clone for exactly that pin
    rather than the request's own (possibly stale or absent) ref.

    A default-repo fallback (no workflow, unpinned project) with no explicit ref
    pins settings.default_workflow_ref rather than None, so the clone lands on
    the fork's known-good commit. An explicit workflow or ref is untouched.
    """
    workflow_url, effective_ref = resolve_workspace_workflow(project, workflow, ref)
    if project.workflow_url is None:
        if not workflow and ref is None:
            ref = settings.default_workflow_ref
        project.workflow_url = workflow_url
        project.workflow_ref = effective_ref
    # A new request supersedes the last attempt's failure, so the project reads
    # "pending" again while this clone runs.
    project.workspace_error = None
    db.commit()
    return workflow_url, project.workflow_ref


def unpin_workspace_workflow(db: Session, project: Project) -> None:
    """Clear a request-time pin that no clone ever fulfilled.

    Called from a clone's failure path (the flow, and a route whose
    `queue_task` call itself fails after the pin already committed), so a
    failed or never-queued clone returns the project to the unpinned,
    retryable state instead of wedging it behind a pin that will never
    resolve. Guards against undoing a clone that actually landed (e.g. racing
    this call): a pin is only cleared when nothing was ever published
    (`workflow_sha` still unset) and no checkout exists on disk. A no-op on an
    already-unpinned project.
    """
    if project.workflow_sha is not None:
        return
    if project_workdir.has_workflow_clone(project):
        return
    if project.workflow_url is None:
        return
    project.workflow_url = None
    project.workflow_ref = None
    db.commit()


def fail_workspace(db: Session, project: Project, error: str) -> None:
    """Record why a clone failed and clear its request-time pin.

    The clone flow's failure path. The pin goes (`unpin_workspace_workflow`),
    so a retry, with the same or another workflow, is accepted again; the
    error stays on the row, so the project reads "failed" with the reason
    rather than looking like one nothing was ever requested for. `error` is
    client-facing text (a sanitized task error), never a filesystem path. A
    no-op when a clone landed after all.
    """
    if project.workflow_sha is not None or project_workdir.has_workflow_clone(project):
        return
    unpin_workspace_workflow(db, project)
    project.workspace_error = error
    db.commit()
