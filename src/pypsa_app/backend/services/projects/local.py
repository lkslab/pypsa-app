"""The local-mode doors: adopt a directory or open one network file as a project."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import (
    DomainError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.project import DirectoryEntry, DirectoryListingResponse
from pypsa_app.backend.services.networks.scan import enqueue_reconcile
from pypsa_app.backend.services.projects.delete import drop_project
from pypsa_app.backend.services.projects.members import ensure_owner
from pypsa_app.backend.services.projects.project import WorkflowPin, create_project
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    is_checkout,
    read_project_identity,
    write_project_identity,
)
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
)
from pypsa_app.backend.workflows.selection import model_for_repo_url

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User

logger = logging.getLogger(__name__)


def register_project_dir(db: Session, path: str | Path, user: User) -> Project:
    """Adopt an existing checkout at ``path`` as a project owned by ``user``."""
    path = Path(path)
    _validate_checkout(path)

    project = _reattach(db, path, user)
    if project is None:
        origin = workdir_git.origin_url(path)
        project = create_project(
            db,
            user,
            path.name,
            path=path,
            workflow=WorkflowPin(origin, workdir_git.head_sha_at(path)),
            model_id=model_for_repo_url(origin),
        )
    elif read_project_identity(path) != project.id:
        write_project_identity(project)

    exclude_app_dir(path, best_effort=True)
    enqueue_reconcile(db, project.id)
    logger.info(
        "Registered project directory",
        extra={"project_id": str(project.id), "path": str(path)},
    )
    return project


def browse_directory(path: str | None) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI."""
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
    """The project this directory already belongs to, repointed at ``path``, or None."""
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
    ensure_owner(project, user.id)
    db.commit()
    db.refresh(project)
    return project


def open_network_file(db: Session, path: str | Path, user: User) -> Project:
    """Open the network file at `path` as a new project, removed if the copy fails."""
    path = Path(path)
    _validate_path(path)
    project = create_project(db, user, path.stem)
    try:
        _stage_copy(project, path)
    except Exception as exc:
        # Read before cleanup: a failed cleanup commit expires the instance.
        project_id = project.id
        # Row first, so a project never outlives its removed directory.
        try:
            drop_project(db, project)
        except Exception:
            logger.warning(
                "Failed to clean up project after failed file open",
                extra={"project_id": str(project_id)},
                exc_info=True,
            )
        if isinstance(exc, OSError):
            msg = f"{path.name} is not a readable network file"
            raise UnprocessableError(msg) from exc
        raise
    enqueue_reconcile(db, project.id)
    return project


def _stage_copy(project: Project, path: Path) -> None:
    """Copy `path` into a staging, never a hardlink to the user's file."""
    upload_id, staged = workdir_uploads.stage_upload(project, path.name)
    try:
        shutil.copy2(path, workdir_uploads.partial_upload_path(staged))
        workdir_uploads.finish_staged_upload(staged)
    except BaseException:
        workdir_uploads.drop_staged_upload(project, upload_id)
        raise


def _validate_path(path: Path) -> None:
    """Refuse anything but an existing network file at an absolute path."""
    if not path.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    try:
        workdir_uploads.check_ingest_name(path.name)
    except DomainError as exc:
        raise UnprocessableError(exc.detail) from exc
    if path.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"only {ACCEPTED_SOURCE_SUFFIXES} files can be opened"
        raise UnprocessableError(msg)
    if not path.is_file():
        msg = f"File not found: {path}"
        raise NotFoundError(msg)
