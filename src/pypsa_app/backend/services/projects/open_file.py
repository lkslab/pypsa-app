"""Opening one network file from the user's own disk as a new project.

The local-mode counterpart to uploading: a provisioned project named after the
file stem is created and the file is converted into its `networks/` folder.
The file is only read, nothing is written next to it, and every open makes a
new project.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError, RegistrationError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.kernel.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
    RecordError,
    convert_to_record,
)
from pypsa_app.backend.services.projects.project import create_project

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)


def open_network_file(db: Session, path: Path, user: User) -> Project:
    """Convert the network file at `path` into a new project named after its stem.

    The project is deleted again if the conversion fails, so a launch that never
    succeeds leaves no orphan project behind.
    """
    _validate_path(path)
    project = create_project(db, owner=user, name=path.stem, description=None)
    try:
        _convert_into(project, path)
    except Exception as exc:
        # Captured before the cleanup try: a failed cleanup commit leaves the
        # session pending-rollback, which would raise reading project.id back
        # off the (now expired) instance inside the except below.
        project_id = project.id
        # The row goes first: if the cleanup commit itself raises, the original
        # failure must still win, and a project row must never survive pointing
        # at a directory already removed.
        try:
            db.delete(project)
            db.commit()
            workdir.delete_project_dir(project)
        except Exception:
            logger.warning(
                "Failed to clean up project after failed file open",
                extra={"project_id": str(project_id)},
                exc_info=True,
            )
        if isinstance(exc, DomainError | OSError):
            msg = f"{path.name} is not a readable network file"
            if isinstance(exc, RecordError):
                msg = f"{msg}: {exc.detail}"
            raise RegistrationError(422, msg) from exc
        raise
    return project


def _convert_into(project: Project, path: Path) -> None:
    workdir.exclude_records(project)
    rel = workdir.upload_record_rel(project, path.name)
    convert_to_record(
        path,
        workdir.upload_record_dest(project, rel),
        staging_root=workdir.conversion_staging_root(project),
        origin="upload",
        source_path=None,
        run_id=None,
        display_name=path.name,
        replace=False,
    )


def _validate_path(path: Path) -> None:
    """Refuse anything but an existing network file at an absolute path."""
    if not path.is_absolute():
        raise RegistrationError(422, "path must be absolute")
    try:
        workdir.check_ingest_name(path.name)
    except DomainError as exc:
        raise RegistrationError(422, exc.detail) from exc
    if path.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"only {ACCEPTED_SOURCE_SUFFIXES} files can be opened"
        raise RegistrationError(422, msg)
    if not path.is_file():
        raise RegistrationError(404, f"File not found: {path}")
