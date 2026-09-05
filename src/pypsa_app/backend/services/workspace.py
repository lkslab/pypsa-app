"""Ground-truth pin for a project's workflow clone.

The pin is the immutable commit the diff story measures against. It fills from
the first run's git_sha; this module supplies the lazy repair for projects that
predate that plumbing, reading the clone HEAD once and persisting it. It also
materializes a workspace up front by cloning and pinning the workflow before any
run, so an agent can edit files from the first turn.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project
from pypsa_app.backend.services import project_workdir, workdir_git
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


class WorkspaceRequestError(Exception):
    """Rejected workspace request.

    status_code is the HTTP status the routes translate to.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def clone_workspace(project_id: uuid.UUID, workflow_url: str, ref: str | None) -> str:
    """Clone and pin a project's workflow, returning the resolved commit SHA.

    Runs in a worker with its own DB session. Idempotent-once: an existing pin
    is never overwritten, so a lost race leaves the first writer's pin intact and
    a second attempt is a no-op that returns the pin already in place.
    """
    # Lazy so the module imports without the runs-extra deps present, and so the
    # backend is resolved through the patched attribute in tests.
    from snakedispatch.backends.local import LocalBackend  # noqa: PLC0415
    from snakedispatch.config import LocalConfig  # noqa: PLC0415

    # Short session, just the pre-clone existence check and early return.
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            msg = f"project {project_id} not found"
            raise ValueError(msg)
        if project.workflow_sha is not None:
            return project.workflow_sha

    # No session held while the clone runs, so a pooled connection is not pinned
    # for the length of this network operation.
    config = LocalConfig(workdir_root=str(settings.projects_path))
    backend = LocalBackend(config)
    result = asyncio.run(
        backend.prepare_keyed(
            job_id=f"workspace-{project_id}",
            workdir_key=str(project_id),
            workflow_url=workflow_url,
            git_ref=ref,
        )
    )

    if result.git_sha is None:
        msg = f"clone of {workflow_url} produced no commit sha"
        raise RuntimeError(msg)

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
        project.workflow_sha = result.git_sha
        db.commit()
        return result.git_sha


def workspace_status(project: Project) -> Literal["absent", "ready"]:
    """ "ready" once the workflow clone exists on disk, else "absent"."""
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
    one needs an http(s) url to clone.
    """
    if project.workflow_url is not None:
        if workflow and workflow != project.workflow_url:
            raise WorkspaceRequestError(
                409, "project is already pinned to a different workflow"
            )
        return project.workflow_url
    if not workflow:
        raise WorkspaceRequestError(409, "project has no workflow; pass one to clone")
    if not is_http_git_url(workflow):
        raise WorkspaceRequestError(422, "workflow must be an http(s) git URL")
    return workflow
