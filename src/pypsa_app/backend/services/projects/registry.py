"""Adopting a directory on this machine as a project.

The checkout is taken as-is, never copied or cloned, and no git state is ever
moved. The app writes only `.pypsa-app/` inside it, plus one exclude line in
`.git/info/exclude`.

Identity lives in `.pypsa-app/project.json`, so a moved checkout reattaches
to its existing project instead of forking a second one.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import RegistrationError
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, User
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.schemas.project import DirectoryEntry, DirectoryListingResponse
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.services.projects.workdir import ensure_app_dir, exclude_app_dir
from pypsa_app.backend.services.projects.workspace import (
    WorkspaceRequestError,
    resolve_workflow_selection,
)
from pypsa_app.backend.services.record import SUPPORTED_SOURCE_SUFFIXES
from snakedispatch.control import APP_DIR

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def register_project_dir(db: Session, path: Path, user: User) -> Project:
    """Adopt an existing checkout at ``path`` as a project owned by ``user``.

    Reattaches when the directory already carries a live project identity or
    sits at a path the app already knows, otherwise creates the row. Either
    way the directory ends up stamped. The workflow url is read off `origin`
    for display only, so any scheme (or no remote at all) is fine.
    """
    _validate_checkout(path)

    project = _reattach(db, path, user)
    if project is None:
        # This bypasses services.projects.project.create_project because that signature
        # has no room for workflow_url/sha, and a second commit to set them
        # afterward would let a poller see the row before they land.
        project = Project(
            name=path.name,
            path=str(path),
            workflow_url=workdir_git.origin_url(path),
            workflow_sha=workdir_git.head_sha_at(path),
        )
        project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
        db.add(project)
        db.commit()
        db.refresh(project)
    if _stored_project_id(path) != project.id:
        _write_identity(project)

    exclude_app_dir(path, best_effort=True)
    logger.info(
        "Registered project directory",
        extra={"project_id": str(project.id), "path": str(path)},
    )
    return project


def clone_and_register(
    path: str, workflow_url: str, ref: str | None, user_id: str
) -> str:
    """Clone ``workflow_url`` into ``path`` and register it, returning its id.

    ``workflow_url`` takes a catalog id or an http(s) URL; it is resolved via
    `resolve_workflow_selection` before cloning. The flow body behind the
    clone-and-register task. Runs in a worker with its own DB session, and
    refuses a target that holds anything, so a mistyped path can never land a
    clone on top of the user's files.
    """
    target = Path(path)
    _validate_clone_target(target)
    try:
        resolved_url, resolved_ref = resolve_workflow_selection(workflow_url, ref)
    except WorkspaceRequestError as exc:
        raise RegistrationError(exc.status_code, exc.detail) from exc

    try:
        workdir_git.clone_repo(resolved_url, target, resolved_ref)
    except GitError as exc:
        raise RegistrationError(422, f"clone failed: {exc}") from exc

    with new_session() as db:
        user = db.get(User, uuid.UUID(user_id))
        if user is None:
            msg = f"user {user_id} not found"
            raise RegistrationError(404, msg)
        return str(register_project_dir(db, target, user).id)


def browse_directory(path: str | None) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI.

    Directories and registerable network files (`.nc`, `.h5`, `.xlsx`).
    Dot-prefixed names stay hidden, the same rule the workdir listing applies.
    """
    root = Path(path).expanduser() if path else Path.cwd()
    if not root.is_absolute():
        raise RegistrationError(422, "path must be absolute")
    if not root.is_dir():
        raise RegistrationError(404, "Directory not found")
    try:
        children = sorted(root.iterdir(), key=lambda child: child.name.lower())
    except OSError as exc:
        raise RegistrationError(403, "Directory not readable") from exc

    entries = []
    for child in children:
        if child.name.startswith("."):
            continue
        if child.is_dir():
            entries.append(
                DirectoryEntry(
                    name=child.name,
                    path=str(child),
                    kind="dir",
                    is_git_repo=_is_git_repo(child),
                )
            )
        elif child.is_file() and child.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES:
            entries.append(
                DirectoryEntry(name=child.name, path=str(child), kind="file")
            )
    # Directories first, so the way down the tree is not buried in files.
    entries.sort(key=lambda entry: entry.kind != "dir")
    parent = str(root.parent) if root.parent != root else None
    return DirectoryListingResponse(path=str(root), parent=parent, entries=entries)


def _is_git_repo(path: Path) -> bool:
    """Whether a directory is a checkout, tolerating one we cannot look into."""
    try:
        return (path / ".git").is_dir()
    except OSError:
        return False


def _validate_checkout(path: Path) -> None:
    """Refuse anything that is not an existing git checkout at an absolute path."""
    if not path.is_absolute():
        msg = "path must be absolute"
        raise RegistrationError(422, msg)
    if not path.is_dir():
        msg = f"directory not found: {path}"
        raise RegistrationError(404, msg)
    if not (path / ".git").is_dir():
        msg = f"not a git repository: {path}"
        raise RegistrationError(422, msg)


def _validate_clone_target(target: Path) -> None:
    """Refuse a clone target that is not an absolute, empty-or-absent directory."""
    if not target.is_absolute():
        msg = "path must be absolute"
        raise RegistrationError(422, msg)
    if not target.exists():
        return
    if not target.is_dir():
        msg = f"target exists and is not a directory: {target}"
        raise RegistrationError(422, msg)
    if any(target.iterdir()):
        msg = f"target directory is not empty: {target}"
        raise RegistrationError(422, msg)


def _reattach(db: Session, path: Path, user: User) -> Project | None:
    """The project this directory already belongs to, repointed at ``path``.

    Two ways in. The directory carries a live identity (it was moved), or it
    carries none but sits at a path a project row already owns (its checkout
    was deleted and cloned again, taking the identity file with it). The
    second repins the row to the new checkout, since the old pin may not even
    exist in it. Returns None when the directory carries no identity, an
    unreadable one, or one naming a project that no longer exists, and no row
    owns its path, all of which fall back to registering fresh rather than
    failing on the unique path.

    Either way, ``user`` ends up an owner. Re-registering a directory they
    hold no membership on, for example after a fresh machine or a restored
    database, adds them as owner rather than refusing.
    """
    project_id = _stored_project_id(path)
    project = db.get(Project, project_id) if project_id is not None else None
    if project is not None:
        project.path = str(path)
    else:
        project = db.scalar(select(Project).where(Project.path == str(path)))
        if project is None:
            return None
        project.workflow_url = workdir_git.origin_url(path)
        project.workflow_sha = workdir_git.head_sha_at(path)
    if not any(member.user_id == user.id for member in project.members):
        project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.commit()
    db.refresh(project)
    return project


def _stored_project_id(path: Path) -> uuid.UUID | None:
    """The project id the directory claims, if it claims a well-formed one."""
    identity = path / APP_DIR / "project.json"
    try:
        stored = json.loads(identity.read_text())["project_id"]
        return uuid.UUID(str(stored))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_identity(project: Project) -> None:
    """Stamp the directory with the project it belongs to, overwriting a stale id."""
    identity = ensure_app_dir(project) / "project.json"
    identity.write_text(json.dumps({"project_id": str(project.id)}))
