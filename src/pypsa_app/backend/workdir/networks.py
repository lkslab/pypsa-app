"""Records and the sources they convert from, as the workdir holds them."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.workdir.paths import (
    UPLOADS_DIR,
    app_dir,
    exclude_app_dir,
    is_checkout,
    project_dir,
)
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    is_record_dir,
    read_stamp,
    record_version,
)
from pypsa_app.backend.workdir.tree import (
    dangling_tier_link,
    resolve_visible,
    visible_stat,
)

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScannedRecord:
    """A record directory found in the workdir, with its stamp if the app wrote one."""

    path: str
    stamp: ConversionStamp | None
    version: str


@dataclass(frozen=True)
class ScannedSource:
    """A network-suffixed file, its stat when seen and the record it converts to."""

    path: str
    size: int
    mtime_ns: int
    record: str


@dataclass(frozen=True)
class NetworkScan:
    """Every record in one workdir by path, and every candidate source by rank.

    Sources are in `SUPPORTED_SOURCE_SUFFIXES` order, then path.
    """

    records: list[ScannedRecord]
    sources: list[ScannedSource]


_STAGING_DIR = "staging"


def record_rel_for(source_rel: str) -> str:
    """The record path a source file converts to: its suffix swapped for `.record`."""
    return PurePosixPath(source_rel).with_suffix(RECORD_SUFFIX).as_posix()


def _scan_dir(
    directory: Path, prefix: str, scan: tuple[list[ScannedRecord], list[str]]
) -> None:
    records, candidates = scan
    try:
        with os.scandir(directory) as entries:
            children = list(entries)
    except OSError:
        return
    for child in children:
        if child.name.startswith("."):
            continue
        rel = f"{prefix}{child.name}"
        try:
            if child.is_dir(follow_symlinks=False):
                path = Path(child.path)
                if is_record_dir(path):
                    records.append(
                        ScannedRecord(rel, read_stamp(path), record_version(path))
                    )
                else:
                    _scan_dir(path, f"{rel}/", scan)
            elif Path(child.name).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES and (
                child.is_file() or dangling_tier_link(Path(child.path))
            ):
                candidates.append(rel)
        except OSError:
            # A live run can remove an entry between the scandir and the stat.
            continue


def scan_networks(project: Project) -> NetworkScan:
    """Walk the workdir for records and for files that could convert into one.

    A file symlink counts only when `resolve_visible` lets it through.
    """
    root = project_dir(project)
    records: list[ScannedRecord] = []
    candidates: list[str] = []
    if root.is_dir():
        _scan_dir(root, "", (records, candidates))
    stats: dict[str, tuple[int, int]] = {}
    for rel in candidates:
        try:
            target = resolve_visible(project, rel, must_exist=True, fetch=False)
            stats[rel] = visible_stat(project, rel, target)
        except (NotFoundError, ForbiddenError, OSError):
            continue
    ranked = sorted(
        stats,
        key=lambda rel: (
            SUPPORTED_SOURCE_SUFFIXES.index(Path(rel).suffix.lower()),
            rel,
        ),
    )
    sources = [
        ScannedSource(rel, stats[rel][0], stats[rel][1], record_rel_for(rel))
        for rel in ranked
    ]
    records.sort(key=lambda record: record.path)
    return NetworkScan(records, sources)


def network_record_dir(project: Project, rel: str) -> Path:
    """The record directory at project path `rel`, or `NotFoundError`."""
    try:
        path = resolve_visible(project, rel, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError, OSError) as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    if not path.is_dir() or not is_record_dir(path):
        msg = "Network not found"
        raise NotFoundError(msg)
    return path


def delete_network_record(project: Project, rel: str) -> None:
    """Remove the record directory at project path `rel`, or `NotFoundError`.

    Renamed aside first, so of two concurrent deletes one reads 404 instead of failing
    mid-rmtree.
    """
    record = network_record_dir(project, rel)
    aside = record.with_name(f".{record.name}.deleting-{uuid.uuid4().hex}")
    try:
        record.rename(aside)
    except FileNotFoundError as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    shutil.rmtree(aside)


def conversion_staging_root(project: Project) -> Path:
    """Where a conversion builds its record before publishing it. Pure path math."""
    return app_dir(project) / _STAGING_DIR


def record_dest(project: Project, source_rel: str) -> Path:
    """Where the record for source `source_rel` is published. Pure path math."""
    return resolve_visible(project, record_rel_for(source_rel), must_exist=False)


def record_matches(project: Project, source: ScannedSource) -> bool:
    """Whether the source's record was converted from the source's current stat."""
    stamp = read_stamp(record_dest(project, source.path))
    return (
        stamp is not None
        and stamp.source_size == source.size
        and stamp.source_mtime_ns == source.mtime_ns
    )


def discard_record(project: Project, source_rel: str) -> None:
    """Remove the record converted from `source_rel`, if there is one."""
    shutil.rmtree(record_dest(project, source_rel), ignore_errors=True)


def discard_orphan_record(project: Project, record_rel: str) -> None:
    """Remove the record at `record_rel` as a delete does, unless its source has
    reappeared."""
    try:
        stamp = read_stamp(network_record_dir(project, record_rel))
        if (
            stamp is not None
            and stamp.source_path
            and os.path.lexists(project_dir(project) / stamp.source_path)
        ):
            return
        delete_network_record(project, record_rel)
    except NotFoundError:
        return
    except OSError:
        logger.warning(
            "Orphan record could not be removed",
            extra={"project_id": str(project.id), "record_path": record_rel},
            exc_info=True,
        )


def exclude_records(project: Project) -> None:
    """Keep converted records out of the checkout's git status, once it is one.

    Keyed on `is_checkout`, since an exclude written into a VM's empty `.git` would
    wedge the clone.
    """
    root = project_dir(project)
    if is_checkout(root):
        exclude_app_dir(root, best_effort=True)


def upload_listing_rel(filename: str) -> str:
    """The workdir path a file named `filename` has in the uploads folder."""
    return f"{UPLOADS_DIR}/{filename}"
