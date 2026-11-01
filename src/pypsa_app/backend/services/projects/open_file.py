"""Opening one network file from the user's disk as a new project."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import (
    DomainError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.services.networks.scan import enqueue_reconcile
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)


def open_network_file(db: Session, path: str | Path, user: User) -> Project:
    """Open the network file at `path` as a new project named after its stem."""
    path = Path(path)
    _validate_path(path)
    project = create_project(db, owner=user, name=path.stem, description=None)
    try:
        _stage_copy(project, path)
    except Exception as exc:
        # Read before cleanup: a failed cleanup commit expires the instance.
        project_id = project.id
        # Row first, so a project never outlives its removed directory.
        try:
            db.delete(project)
            db.commit()
            workdir_paths.delete_project_dir(project)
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
