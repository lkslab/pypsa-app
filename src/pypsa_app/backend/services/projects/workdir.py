"""A project's workdir over HTTP: the listing, one file, and an upload."""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.project import (
    WorkdirEntryResponse,
    WorkdirListingResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.utils.uploads import max_upload_bytes
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.tree import (
    FileChangedError,
    list_workdir,
    open_workdir_file,
    resolve_workdir_file,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workdir.tree import WorkdirEntry


def _entry_response(entry: WorkdirEntry) -> WorkdirEntryResponse:
    return WorkdirEntryResponse(
        name=entry.name, path=entry.path, kind=entry.kind, size=entry.size
    )


def workdir_listing(project: Project, path: str) -> WorkdirListingResponse:
    """The immediate children of the workdir directory at `path`."""
    entries = [_entry_response(entry) for entry in list_workdir(project, path)]
    normalized = posixpath.normpath(path)
    return WorkdirListingResponse(
        path="" if normalized == "." else normalized, entries=entries
    )


def workdir_file(project: Project, path: str) -> Path:
    """The existing workdir file at `path`."""
    return resolve_workdir_file(project, path)


def read_workdir_file(project: Project, path: str, limit: int) -> bytes:
    """Up to `limit` bytes of the visible workdir file at `path`."""
    try:
        with open_workdir_file(project, path) as handle:
            return handle.read(limit)
    except FileChangedError as e:
        msg = f"Could not read {path!r}: {e}"
        raise UnprocessableError(msg) from e


def _write(
    db: Session, access: Access, path: str, chunks: Iterable[bytes]
) -> WorkdirEntryResponse:
    require(access, ProjectRole.EDITOR)
    project = access.project
    require_workdir_writable(db, project)
    entry = tree.write_workdir_file(project, path, chunks, max_upload_bytes())
    return _entry_response(entry)


def upload_workdir_file(
    db: Session, access: Access, path: str, chunks: Iterable[bytes]
) -> WorkdirEntryResponse:
    """Stream `chunks` to the workdir-relative `path` under the upload size limit."""
    return _write(db, access, path, chunks)


def write_workdir_file(
    db: Session, access: Access, path: str, content: str
) -> WorkdirEntryResponse:
    """Write `content` to the workdir-relative `path` under the upload size limit."""
    return _write(db, access, path, [content.encode()])
