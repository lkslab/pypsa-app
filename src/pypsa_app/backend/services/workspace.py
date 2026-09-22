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
from pypsa_app.backend.workflow_catalog import get_entry, supported_ids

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


WorkspaceStatus = Literal["absent", "ready", "failed"]


def workspace_status(project: Project) -> WorkspaceStatus:
    """Report "ready" once the clone exists on disk, "failed" when the last
    attempt left an error and no clone landed, else "absent".
    """
    if project_workdir.has_workflow_clone(project):
        return "ready"
    if project.workspace_error is not None:
        return "failed"
    return "absent"


def record_workspace_failure(project_id: uuid.UUID, error: str) -> None:
    """Persist a clone attempt's failure text, in its own session.

    Called from the flow's own failure path and from a route whose
    ``queue_task`` call fails after the pin already committed, so a project
    left pinned but never cloned reports why instead of sitting at "absent"
    forever. The pin stays put, a retry must pass the same url or none. A
    landed clone always wins, a late failure record racing behind one that
    already published its sha is dropped rather than stamping a stale error
    onto an otherwise-ready workspace.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            return
        if project.workflow_sha is not None:
            return
        project.workspace_error = error
        db.commit()


def begin_workspace_attempt(db: Session, project: Project) -> None:
    """Clear a stale failure before a (re)queued clone attempt runs.

    Called from both create routes right after ``pin_workspace_workflow``, so
    a retried clone starts from a clean slate instead of a previous failure's
    text lingering once a new attempt is in flight.
    """
    project.workspace_error = None
    db.commit()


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


def resolve_workflow_selection(
    workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """The (url, ref) a `workflow`/`ref` request pair resolves to, project-independent.

    The one choke point every workspace-pinning path routes through, shared by
    the project route, the agent back-channel and local registration. In order:

    1. A falsy `workflow` substitutes `settings.default_workflow`, remembering
       that the selection came from the default (a local flag) rather than the
       caller.
    2. A catalog id resolves to the entry's `repo_url`; the caller's own `ref`
       overrides the entry's `pinned_ref` when given, but `default_workflow_ref`
       never applies to a catalog id even on the default path.
    3. An http(s) URL passes through as-is; its ref is the caller's own `ref`
       when given, else `default_workflow_ref` but only when this URL came from
       the default-substitution path (a raw URL the caller typed themselves
       never picks up the default ref).
    4. Anything else is a 422 naming the supported catalog ids and stating that
       an http(s) git URL is also accepted.
    """
    selection = workflow
    from_default = False
    if not selection:
        selection = settings.default_workflow
        from_default = True

    entry = get_entry(selection)
    if entry is not None:
        return entry.repo_url, ref if ref is not None else entry.pinned_ref

    if is_http_git_url(selection):
        if ref is not None:
            return selection, ref
        return selection, settings.default_workflow_ref if from_default else None

    msg = (
        f"unknown workflow {selection!r}: expected one of {supported_ids()} "
        "or an http(s) git URL"
    )
    raise WorkspaceRequestError(422, msg)


def default_workflow_url() -> str:
    """The url `settings.default_workflow` resolves to."""
    return resolve_workflow_selection(None, None)[0]


def pin_workspace_workflow(
    db: Session, project: Project, workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """Resolve and pin the workflow to clone, before the clone even starts.

    Shared by the project route and the agent back-channel so both record the
    same pin at request time rather than leaving it to `clone_workspace` once
    the clone lands: the agent's project narration branches on `workflow_url`
    to tell a materializing clone apart from a genuinely unpinned project, so
    that field has to be true for the whole clone window, not just at the end
    of it. `clone_workspace` still owns `workflow_sha`.

    An explicit `workflow` is resolved and compared against a pinned project's
    `workflow_url` — so a catalog id resolving to the pinned url is accepted (a
    no-op) and a different resolved url 409s. A falsy `workflow` on an already-
    pinned project skips resolution entirely and returns the existing pin
    as-is, a requeue rather than a fresh default-substitution: the default only
    ever applies to an unpinned project. An unpinned project resolves the
    request (falling back to the default when `workflow` is falsy) and writes
    the resolved (url, ref).

    Returns the effective (url, ref) pin — the one just written, or the one
    already on the row — so a caller queues the clone for exactly that pin
    rather than the request's own (possibly stale or absent) ref.
    """
    if project.workflow_url is not None:
        if workflow:
            workflow_url, _ = resolve_workflow_selection(workflow, ref)
            if workflow_url != project.workflow_url:
                raise WorkspaceRequestError(
                    409, "project is already pinned to a different workflow"
                )
        return project.workflow_url, project.workflow_ref
    workflow_url, resolved_ref = resolve_workflow_selection(workflow, ref)
    project.workflow_url = workflow_url
    project.workflow_ref = resolved_ref
    db.commit()
    return workflow_url, project.workflow_ref
