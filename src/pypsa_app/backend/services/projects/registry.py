"""Adopting a directory on this machine as a project.

The checkout is taken as-is, never copied or cloned, and no git state is ever
moved. The app writes only its own dir inside it, plus one line in the
checkout's exclude list.

Identity lives in the identity file of that dir, so a moved checkout reattaches
to its existing project instead of forking a second one.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, User
from pypsa_app.backend.schemas.project import DirectoryEntry, DirectoryListingResponse
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    is_checkout,
    read_project_identity,
    write_project_identity,
)
from pypsa_app.backend.workdir.record import SUPPORTED_SOURCE_SUFFIXES

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def register_project_dir(db: Session, path: str | Path, user: User) -> Project:
    """Adopt an existing checkout at ``path`` as a project owned by ``user``.

    Reattaches when the directory already carries a live project identity or
    sits at a path the app already knows, otherwise creates the row. Either
    way the directory ends up stamped. The workflow url is read off `origin`
    for display only, so any scheme (or no remote at all) is fine.
    """
    path = Path(path)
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
    if read_project_identity(path) != project.id:
        write_project_identity(project)

    exclude_app_dir(path, best_effort=True)
    logger.info(
        "Registered project directory",
        extra={"project_id": str(project.id), "path": str(path)},
    )
    return project


def browse_directory(path: str | None) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI.

    Directories and registerable network files (`.nc`, `.h5`, `.xlsx`).
    Dot-prefixed names stay hidden, the same rule the workdir listing applies.
    """
    root = Path(path).expanduser() if path else Path.cwd()
    if not root.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    if not root.is_dir():
        msg = "Directory not found"
        raise NotFoundError(msg)
    try:
        children = sorted(root.iterdir(), key=lambda child: child.name.lower())
    except OSError as exc:
        msg = "Directory not readable"
        raise ForbiddenError(msg) from exc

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
        return is_checkout(path)
    except OSError:
        return False


def _validate_checkout(path: Path) -> None:
    """Refuse anything that is not an existing git checkout at an absolute path."""
    if not path.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    if not path.is_dir():
        msg = f"directory not found: {path}"
        raise NotFoundError(msg)
    if not is_checkout(path):
        msg = f"not a git repository: {path}"
        raise UnprocessableError(msg)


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
    project_id = read_project_identity(path)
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
