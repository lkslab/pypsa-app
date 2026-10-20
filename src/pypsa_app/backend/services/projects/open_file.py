"""Opening one network file from the user's own disk as a new project.

The local-mode counterpart to uploading: a provisioned project named after the
file stem is created and the file is converted into its `networks/` folder.
The file is only read, nothing is written next to it (the project keeps a
copy of it beside the record), and every open makes a new project.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import (
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
    convert_to_record,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)


def open_network_file(db: Session, path: str | Path, user: User) -> Project:
    """Convert the network file at `path` into a new project named after its stem.

    The project is deleted again if the conversion fails, so a launch that never
    succeeds leaves no orphan project behind.
    """
    path = Path(path)
    _validate_path(path)
    project = create_project(db, owner=user, name=path.stem, description=None)
    try:
        _convert_into(project, path)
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
        if isinstance(exc, DomainError | OSError):
            msg = f"{path.name} is not a readable network file"
            if isinstance(exc, UnprocessableError | UnavailableError):
                msg = f"{msg}: {exc.detail}"
            raise UnprocessableError(msg) from exc
        raise
    return project


def _convert_into(project: Project, path: Path) -> None:
    workdir_networks.exclude_records(project)
    while True:
        rel = workdir_uploads.upload_record_rel(project, path.name)
        source_rel = workdir_uploads.upload_source_rel(rel, path.name)
        # A copy: a hardlink would let a write to the project's file reach the user's.
        placed = workdir_uploads.place_upload_source(
            project, path, source_rel, link=False
        )
        try:
            convert_to_record(
                placed,
                workdir_uploads.upload_record_dest(project, rel),
                staging_root=workdir_networks.conversion_staging_root(project),
                origin="upload",
                source_path=source_rel,
                run_id=None,
                display_name=path.name,
                replace=False,
            )
        except FileExistsError:
            placed.unlink(missing_ok=True)
            continue
        except BaseException:
            placed.unlink(missing_ok=True)
            raise
        try:
            workdir_uploads.publish_upload_source(project, placed, source_rel, rel)
        except FileExistsError:
            continue
        return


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
