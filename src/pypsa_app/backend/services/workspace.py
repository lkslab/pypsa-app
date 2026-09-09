"""Ground-truth pin for a project's workflow clone.

The pin is the immutable commit the diff story measures against. It fills from
the first run's git_sha; this module supplies the lazy repair for projects that
predate that plumbing, reading the clone HEAD once and persisting it. It also
materializes a workspace up front by cloning and pinning the workflow before any
run, so an agent can edit files from the first turn.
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
    """Clone and pin a project's workflow, returning the resolved commit SHA.

    Runs in a worker with its own DB session. Idempotent-once: an existing pin
    is never overwritten, so a lost race leaves the first writer's pin intact and
    a second attempt is a no-op that returns the pin already in place. Raises
    GitError (git's own stderr) on a clone failure.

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
        if dest.is_dir() and any(dest.iterdir()):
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
        project.workflow_url = workflow_url
        project.workflow_ref = ref
        project.workflow_sha = sha
        db.commit()
        return sha


def workspace_status(project: Project) -> Literal["absent", "ready"]:
    """Report "ready" once the workflow clone exists on disk, else "absent"."""
    return "ready" if project_workdir.has_workflow_clone(project) else "absent"


def ensure_ground_truth(db: Session, project: Project) -> str | None:
    """Return the project's pinned SHA, repairing it from the clone HEAD once.

    Returns the existing pin untouched when set. Repairs sha from the clone HEAD
    only when workflow_url is already set, since a clone always implies a pinned
    URL. Returns None with no write otherwise, so the clone task stays the sole
    atomic establisher of a fresh pin and never publishes a sha with a None url.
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


def resolve_workspace_workflow(project: Project, workflow: str | None) -> str:
    """The workflow url to clone, validated. 409 on a pin conflict, 422 on a bad url.

    Shared with the agent back-channel so both surfaces validate identically. A
    pinned project ignores a matching url and rejects a different one; an unpinned
    one falls back to the app's default workflow when no url is passed, and needs
    an http(s) url otherwise. The default itself is trusted config and skips the
    url check.
    """
    if project.workflow_url is not None:
        if workflow and workflow != project.workflow_url:
            raise WorkspaceRequestError(
                409, "project is already pinned to a different workflow"
            )
        return project.workflow_url
    if not workflow:
        return settings.default_workflow_repo
    if not is_http_git_url(workflow):
        raise WorkspaceRequestError(422, "workflow must be an http(s) git URL")
    return workflow
