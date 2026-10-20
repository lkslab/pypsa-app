"""Uploads: the staging of a received file and its placement beside its record."""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.workdir.networks import delete_network_record
from pypsa_app.backend.workdir.paths import UPLOADS_DIR, app_dir, project_dir
from pypsa_app.backend.workdir.record import RECORD_SUFFIX, SUPPORTED_SOURCE_SUFFIXES
from pypsa_app.backend.workdir.tree import resolve_visible

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

_STAGED_UPLOADS_DIR = "uploads"


@dataclass(frozen=True)
class StagedUpload:
    """An upload received and waiting for its conversion task to finish."""

    upload_id: str
    filename: str
    staged_at: float


# Room kept under the 255-byte name limit for `-N.record`.
_MAX_INGEST_NAME_BYTES = 200


def check_ingest_name(filename: str) -> str:
    """The base name of `filename`, or `UnprocessableError` when it cannot be ingested.

    Refused: a NUL, a dot-prefixed name (its record would be hidden from every
    listing), and one too long in bytes to leave room for `-N.record`.
    """
    name = PurePosixPath(filename).name
    if "\x00" in name:
        msg = "File name must not contain a NUL character"
        raise UnprocessableError(msg)
    if name.startswith("."):
        msg = "File name must not start with a dot"
        raise UnprocessableError(msg)
    if len(name.encode("utf-8", errors="surrogateescape")) > _MAX_INGEST_NAME_BYTES:
        msg = f"File name must be at most {_MAX_INGEST_NAME_BYTES} bytes"
        raise UnprocessableError(msg)
    return name


def _source_stems(directory: Path) -> set[str]:
    """Case-folded stems of the source files in `directory`.

    Their records would share a path. Folded so a case-insensitive filesystem
    cannot keep picking a taken name.
    """
    try:
        names = os.listdir(directory)  # noqa: PTH208 - names only
    except OSError:
        return set()
    return {
        Path(n).stem.casefold()
        for n in names
        if Path(n).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES
    }


def upload_record_rel(project: Project, filename: str) -> str:
    """The first free `networks/<stem>.record`, then `<stem>-2.record`, and so on.

    A name is taken by an existing path or by a source file next to it that
    converts to the same record.
    """
    stem = PurePosixPath(filename).stem
    root = project_dir(project)
    sources = _source_stems(root / UPLOADS_DIR)
    for index in itertools.count(1):
        name = stem if index == 1 else f"{stem}-{index}"
        rel = f"{UPLOADS_DIR}/{name}{RECORD_SUFFIX}"
        if name.casefold() not in sources and not os.path.lexists(root / rel):
            return rel
    raise AssertionError  # pragma: no cover - the count is unbounded


def upload_record_dest(project: Project, rel: str) -> Path:
    """Where the upload record `rel` (from `upload_record_rel`) is published."""
    return resolve_visible(project, rel, must_exist=False)


def upload_source_rel(record_rel: str, filename: str) -> str:
    """The source path kept beside upload record `record_rel`, in its file's suffix."""
    return (
        PurePosixPath(record_rel).with_suffix(PurePosixPath(filename).suffix).as_posix()
    )


def place_upload_source(
    project: Project, source: Path, source_rel: str, *, link: bool
) -> Path:
    """Put `source` beside its record under a hidden name, for `publish_upload_source`.

    The dot-prefixed name keeps scans from queueing a conversion before the
    record is published. `link` hardlinks, only safe for app-owned staging, else
    the file is copied. Nothing is left behind on failure.
    """
    final = resolve_visible(project, source_rel, must_exist=False)
    final.parent.mkdir(parents=True, exist_ok=True)
    dest = final.with_name(f".{uuid.uuid4().hex[:12]}-{final.name}")
    if link:
        try:
            os.link(source, dest)
        except OSError:
            pass
        else:
            return dest
    try:
        shutil.copy2(source, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def publish_upload_source(
    project: Project, placed: Path, source_rel: str, record_rel: str
) -> None:
    """Move the file `place_upload_source` returned to its final name `source_rel`.

    A hardlink then unlink, so the inode and stat the record's stamp holds
    survive and a file that appeared at `source_rel` meanwhile is never
    overwritten. On any failure `placed` is removed and the record just
    published at `record_rel` is discarded, since a record without its source
    would be swept as an orphan; a name taken meanwhile is a `FileExistsError`.
    """
    final = resolve_visible(project, source_rel, must_exist=False)
    try:
        os.link(placed, final)
    except BaseException:
        placed.unlink(missing_ok=True)
        with contextlib.suppress(NotFoundError):
            delete_network_record(project, record_rel)
        raise
    placed.unlink(missing_ok=True)


def remove_source(project: Project, source_rel: str) -> None:
    """Delete the source file at `source_rel`, tolerating one already gone.

    A failed unlink raises: the caller must not report the source deleted.
    """
    resolve_visible(project, source_rel, must_exist=False).unlink(missing_ok=True)


def _staged_dir(project: Project, upload_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        msg = "Network not found"
        raise NotFoundError(msg)
    return app_dir(project) / _STAGED_UPLOADS_DIR / upload_id


def stage_upload(project: Project, filename: str) -> tuple[str, Path]:
    """Make a staging dir for an incoming file and return its id and file path.

    The file keeps its own name, since pypsa reads by suffix, and is touched
    empty so the dir always holds exactly one entry. The dir sits under
    `.pypsa-app/`, which a scan never lists.
    """
    name = PurePosixPath(filename).name
    upload_id = uuid.uuid4().hex
    directory = _staged_dir(project, upload_id)
    directory.mkdir(parents=True)
    path = directory / name
    path.touch()
    return upload_id, path


def _staged_file(directory: Path) -> Path | None:
    """The one regular file of a staging dir, None when it holds none."""
    try:
        return next((child for child in directory.iterdir() if child.is_file()), None)
    except OSError:
        return None


def staged_upload_path(project: Project, upload_id: str) -> Path:
    """The staged file of upload `upload_id`, or `NotFoundError`."""
    path = _staged_file(_staged_dir(project, upload_id))
    if path is None:
        msg = "Network not found"
        raise NotFoundError(msg)
    return path


def list_staged_uploads(project: Project) -> list[StagedUpload]:
    """Every upload staged on the project, in id order (random, not age order)."""
    root = app_dir(project) / _STAGED_UPLOADS_DIR
    if not root.is_dir():
        return []
    found: list[StagedUpload] = []
    for directory in sorted(root.iterdir()):
        path = _staged_file(directory)
        if path is None:
            continue
        try:
            staged_at = path.stat().st_mtime
        except OSError:
            continue
        found.append(StagedUpload(directory.name, path.name, staged_at))
    return found


def drop_staged_upload(project: Project, upload_id: str) -> None:
    """Remove an upload's staging, tolerating one already gone."""
    shutil.rmtree(_staged_dir(project, upload_id), ignore_errors=True)
