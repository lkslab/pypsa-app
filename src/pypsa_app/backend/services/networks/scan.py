"""The network listing, a pure scan of the workdir, the verdict rows and the staging."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend import jobs
from pypsa_app.backend.models import SourceOrigin, VerdictKind
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.services.networks.verdicts import db_clock, read_verdicts
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.record import RECORD_FORMAT, network_name

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import NetworkSourceVerdict, Project
    from pypsa_app.backend.workdir.networks import (
        NetworkScan,
        ScannedRecord,
        ScannedSource,
    )
    from pypsa_app.backend.workdir.record import ConversionStamp
    from pypsa_app.backend.workdir.uploads import StagedUpload

# A record younger than this is never swept, an upload publishes it before its source.
ORPHAN_GRACE_SECONDS = 60.0


@dataclass(frozen=True)
class NetworkListing:
    """The listing, and the work it found due for a reconcile."""

    entries: list[NetworkEntry] = field(default_factory=list)
    due_sources: list[ScannedSource] = field(default_factory=list)
    # Records whose source is gone, left out of `entries`.
    orphans: list[str] = field(default_factory=list)
    uploads: list[StagedUpload] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    @property
    def due(self) -> bool:
        """Whether any of the four work lists holds something."""
        return bool(self.due_sources or self.orphans or self.uploads or self.stale)

    def work_keys(self) -> frozenset[str]:
        """One key per due item, so two listings can tell new work from seen work."""
        return frozenset(
            [s.path for s in self.due_sources]
            + self.orphans
            + [u.upload_id for u in self.uploads]
            + self.stale
        )


def display_name(stamp: ConversionStamp | None, path: str) -> str:
    return network_name(stamp.name if stamp else "") or PurePosixPath(path).stem


def ready_entry(record: ScannedRecord) -> NetworkEntry:
    stamp = record.stamp
    return NetworkEntry(
        path=record.path,
        state="ready",
        name=display_name(stamp, record.path),
        run_id=UUID(stamp.run_id) if stamp and stamp.run_id else None,
        source_path=stamp.source_path if stamp else None,
        version=record.version,
        origin=stamp.origin if stamp else "workflow",
    )


def _pending_entry(
    source: ScannedSource,
    state: Literal["converting", "failed"],
    *,
    path: str,
    error: str | None = None,
) -> NetworkEntry:
    return NetworkEntry(
        path=path,
        state=state,
        name=PurePosixPath(source.path).stem,
        error=error,
        source_path=source.path,
        origin="converted",
    )


def _is_stale_record(source: ScannedSource, record: ScannedRecord | None) -> bool:
    """Whether the record is missing or was converted from another stat."""
    if record is None:
        return True
    stamp = record.stamp
    if stamp is None:
        return False
    return (
        stamp.format != RECORD_FORMAT
        or stamp.source_size != source.size
        or stamp.source_mtime_ns != source.mtime_ns
    )


def _is_orphan(
    record: ScannedRecord, sources: set[str], source_records: set[str]
) -> bool:
    """Whether the app converted `record` from a source that is gone."""
    stamp = record.stamp
    if stamp is None:
        return False
    if time.time() - int(record.version) / 1e9 < ORPHAN_GRACE_SECONDS:
        return False
    if stamp.source_path is None:
        return record.path not in source_records
    return stamp.source_path not in sources


def is_due(verdict: NetworkSourceVerdict | None, now: datetime) -> bool:
    """Whether work on a path with this verdict, or none, is due now."""
    if verdict is None:
        return True
    return verdict.transient and (verdict.retry_at is None or verdict.retry_at <= now)


def upload_failure(verdict: NetworkSourceVerdict | None) -> NetworkSourceVerdict | None:
    """The verdict when it is a failure an upload left, else None."""
    if (
        verdict is not None
        and verdict.kind is VerdictKind.FAILED
        and verdict.origin is SourceOrigin.UPLOAD
    ):
        return verdict
    return None


def _upload_verdict(
    verdicts: dict[str, NetworkSourceVerdict], listing_rel: str
) -> NetworkSourceVerdict | None:
    """The failure an upload left at its listing path, matched by path."""
    return upload_failure(verdicts.get(listing_rel))


def _scan_sources(
    found: NetworkScan,
    verdicts: dict[str, NetworkSourceVerdict],
    now: datetime,
) -> tuple[list[NetworkEntry], list[ScannedSource], set[str]]:
    """The unconverted entries, the due sources and the records they supersede."""
    records = {record.path: record for record in found.records}
    pending: list[NetworkEntry] = []
    due_sources: list[ScannedSource] = []
    superseded: set[str] = set()
    claimed: set[str] = set()
    for source in found.sources:
        record = records.get(source.record)
        conflict = source.record in claimed
        if not conflict and not _is_stale_record(source, record):
            claimed.add(source.record)
            continue
        verdict = verdicts.get(source.path)
        if verdict and (verdict.size, verdict.mtime_ns) != (
            source.size,
            source.mtime_ns,
        ):
            verdict = None
        if verdict is not None and verdict.kind is VerdictKind.NOT_NETWORK:
            continue
        if conflict:
            error = f"another network file already converts to {source.record}"
            pending.append(
                _pending_entry(source, "failed", path=source.path, error=error)
            )
            continue
        claimed.add(source.record)
        if record is not None:
            superseded.add(record.path)
        path = source.record if record is not None else source.path
        if verdict is not None and not verdict.transient:
            pending.append(
                _pending_entry(source, "failed", path=path, error=verdict.detail)
            )
            continue
        pending.append(_pending_entry(source, "converting", path=path))
        if is_due(verdict, now):
            due_sources.append(source)
    return pending, due_sources, superseded


def _scan_uploads(
    project: Project,
    verdicts: dict[str, NetworkSourceVerdict],
    sources: set[str],
    now: datetime,
) -> tuple[list[NetworkEntry], list[StagedUpload], list[str]]:
    """The upload entries, the due uploads and the staging ids to drop."""
    # Ids first, so an upload finishing in between is held, never stale.
    staging_ids = workdir_uploads.list_staging_ids(project)
    staged = workdir_uploads.list_staged_uploads(project)
    held = {u.upload_id for u in staged}
    stale = [upload_id for upload_id in staging_ids if upload_id not in held]
    entries: list[NetworkEntry] = []
    due: list[StagedUpload] = []
    listing_paths: set[str] = set()
    for upload in staged:
        rel = workdir_networks.upload_listing_rel(upload.filename)
        listing_paths.add(rel)
        entries.append(
            NetworkEntry(
                path=rel,
                state="converting",
                name=PurePosixPath(upload.filename).stem,
                origin="upload",
            )
        )
        verdict = _upload_verdict(verdicts, rel)
        if verdict is not None and not verdict.transient:
            stale.append(upload.upload_id)
        elif is_due(verdict, now):
            due.append(upload)
    entries.extend(
        NetworkEntry(
            path=path,
            state="failed",
            name=PurePosixPath(path).stem,
            error=verdict.detail,
            origin="upload",
        )
        for path in verdicts
        if (verdict := _upload_verdict(verdicts, path)) is not None
        and path not in sources
        and path not in listing_paths
    )
    return entries, due, stale


def scan(db: Session, project: Project, *, live: bool) -> NetworkListing:
    """List the networks and the work due, none while a run is `live`."""
    found = workdir_networks.scan_networks(project)
    verdicts = read_verdicts(db, project)
    now = db_clock(db)
    sources = {source.path for source in found.sources}
    source_records = {source.record for source in found.sources}
    orphans = [r.path for r in found.records if _is_orphan(r, sources, source_records)]
    pending, due_sources, superseded = _scan_sources(found, verdicts, now)
    uploads, due_uploads, stale = _scan_uploads(project, verdicts, sources, now)
    ready = [
        ready_entry(r)
        for r in found.records
        if r.path not in superseded and r.path not in orphans
    ]
    entries = sorted([*ready, *pending, *uploads], key=lambda entry: entry.path)
    if live:
        return NetworkListing(entries=entries, sources=sources)
    return NetworkListing(
        entries=entries,
        due_sources=due_sources,
        orphans=orphans,
        uploads=due_uploads,
        stale=stale,
        sources=sources,
    )


def enqueue_reconcile(db: Session, project_id: UUID) -> bool:
    """Open a `reconcile` job unless one is open, true when it did. Commits."""
    if jobs.open_job(db, "reconcile", project_id) is not None:
        return False
    jobs.enqueue(db, "reconcile", project_id, group_key=None)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def list_networks(db: Session, project: Project) -> ProjectNetworkListResponse:
    """The project's networks, opening a reconcile job when work is due."""
    listing = scan(db, project, live=live_run(db, project) is not None)
    if listing.due:
        enqueue_reconcile(db, project.id)
    return ProjectNetworkListResponse(data=listing.entries)


def queue_record_conversion(db: Session, project: Project) -> None:
    """Scan the project and open a reconcile job when a conversion is due. Commits
    only when it opens one."""
    list_networks(db, project)


def ready_networks(db: Session, project: Project) -> list[NetworkEntry]:
    """The `ready` entries of `list_networks`."""
    return [
        entry for entry in list_networks(db, project).data if entry.state == "ready"
    ]
