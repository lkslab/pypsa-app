"""A project's workdir over HTTP: the listing, one file, and an upload."""

from __future__ import annotations

import asyncio
import functools
import posixpath
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.project import (
    WorkdirEntryResponse,
    WorkdirListingResponse,
    WorkdirRefreshResponse,
    WorkdirSourceResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.utils.uploads import max_upload_bytes
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.tree import (
    FileChangedError,
    open_workdir_file,
    resolve_visible,
    resolve_workdir_file,
    walk_visible,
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


def workdir_listing(db: Session, project: Project, path: str) -> WorkdirListingResponse:
    """The immediate children of the workdir directory at `path`, backend files too."""
    listing = files.index(db, project, path)
    return WorkdirListingResponse(
        path=listing.path,
        entries=[
            WorkdirEntryResponse(
                name=e.name,
                path=e.path,
                kind=e.kind,
                size=e.size,
                state=e.state,
                source=e.source,
                bytes_done=e.bytes_done,
                bytes_total=e.bytes_total,
            )
            for e in listing.entries
        ],
        stale=listing.stale,
        run_id=listing.run_id,
    )


@dataclass(frozen=True)
class WorkdirArchive:
    """A directory to stream as a zip: its name and (archive name, hub file) pairs."""

    name: str
    files: list[tuple[str, Path]]


def _refuse_escape(project: Project, path: str) -> None:
    """Raise `ForbiddenError` for a path that leaves the workdir, which the door would
    answer as `missing`, turning a 403 into a 404."""
    resolve_visible(project, path, must_exist=False)


async def workdir_file(db: Session, project: Project, path: str) -> Path:
    """The workdir file at `path`, fetched to the hub first when it lives on a backend.

    Goes through the door for every path: a file already on the hub is served as is,
    also while a run is live. Raises a `FileStateError` for a file the hub cannot
    serve.
    """
    await asyncio.to_thread(_refuse_escape, project, path)
    state = await files.materialize_file(db, project, path)
    files.raise_unless_servable(state)
    return await asyncio.to_thread(
        functools.partial(resolve_workdir_file, project, path)
    )


_BLOCKING_ORDER = ("live", "too_large", "filling", "remote")


def _directory_error(path: str, states: list[FileState]) -> None:
    """Raise for a directory with a file the hub cannot serve yet."""
    for blocking in _BLOCKING_ORDER:
        group = [s for s in states if s.state == blocking]
        if not group:
            continue
        first = group[0]
        # Each file of a fill carries the fill's whole progress; count a fill once.
        fills = list({s.fill_id: s for s in group if s.bytes_done is not None}.values())
        files.raise_unless_servable(
            replace(
                first,
                path=path,
                size=sum(s.size or 0 for s in group),
                bytes_done=sum(s.bytes_done or 0 for s in fills) if fills else None,
                bytes_total=sum(s.bytes_total or 0 for s in fills) if fills else None,
            )
        )


async def workdir_download(
    db: Session, project: Project, path: str
) -> Path | WorkdirArchive:
    """A workdir file, or a directory as an archive once every file in it is on the hub.

    Both go through the door. A directory with a file the hub cannot serve answers the
    first state that applies among live, too_large, filling and remote, with the sum
    of the sizes; `missing` files are skipped. The workdir root is refused.
    """
    wanted = files.normalize(path)
    if not wanted:
        msg = "Download a file or a subdirectory; the whole workdir is not offered."
        raise UnprocessableError(msg)
    await asyncio.to_thread(_refuse_escape, project, path)
    states = await files.materialize(db, project, [wanted])
    if len(states) == 1 and states[0].path == wanted:
        files.raise_unless_servable(states[0])
        target = await asyncio.to_thread(
            functools.partial(resolve_workdir_file, project, wanted)
        )
        if target.is_file():
            return target
    else:
        _directory_error(wanted, states)
    listed = await asyncio.to_thread(walk_visible, project, wanted)
    if not listed:
        files.raise_unless_servable(FileState(wanted, "missing"))
    return WorkdirArchive(posixpath.basename(wanted) or "workdir", listed)


async def refresh_workdir(
    db: Session, project: Project, source: str | None
) -> WorkdirRefreshResponse:
    """Re-index one source, or every usable source for None, and report the headers."""
    headers = await files.refresh_sources(
        db, project, None if source is None else [source]
    )
    return WorkdirRefreshResponse(
        sources=[
            WorkdirSourceResponse(
                name=name,
                run_id=h.run_id,
                indexed_at=h.indexed_at,
                refreshed_at=h.refreshed_at,
            )
            for name, h in headers.items()
        ]
    )


def read_workdir_file(project: Project, path: str, limit: int) -> bytes:
    """Up to `limit` bytes of the visible workdir file at `path`."""
    try:
        with open_workdir_file(project, path) as handle:
            return handle.read(limit)
    except FileChangedError as e:
        msg = f"Could not read {path!r}: {e}"
        raise UnprocessableError(msg) from e


def _write(
    db: Session, access: Access, path: str, chunks: Iterable[bytes], *, cause: str
) -> WorkdirEntryResponse:
    require(access, ProjectRole.EDITOR)
    project = access.project
    require_workdir_writable(db, project)
    # An upload shares its bytes with the snapshot via the tier; a write stays a file.
    entry = tree.write_workdir_file(
        project,
        path,
        chunks,
        max_upload_bytes(),
        tiered=cause == "upload" and bucket() is not None,
    )
    request_publish(db, project.id, cause=cause)
    db.commit()
    return _entry_response(entry)


def upload_workdir_file(
    db: Session, access: Access, path: str, chunks: Iterable[bytes]
) -> WorkdirEntryResponse:
    """Stream `chunks` to the workdir-relative `path` under the upload size limit."""
    return _write(db, access, path, chunks, cause="upload")


def write_workdir_file(
    db: Session, access: Access, path: str, content: str
) -> WorkdirEntryResponse:
    """Write `content` to the workdir-relative `path` under the upload size limit."""
    return _write(db, access, path, [content.encode()], cause="write")
