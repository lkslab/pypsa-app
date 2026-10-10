"""A project's networks, as the records its workdir holds.

Listing scans the workdir and doubles as the change detector: a network file
that is new or whose stat no longer matches its record's stamp is due for
conversion, a file whose header is no network is remembered and never listed,
and a conversion that failed is remembered per stat so it is not retried until
the file changes. Conversion itself goes through `convert_project_source`, the
one path finalize, registration, the scan and upload share.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pypsa_app.backend.errors import DomainError, NotFoundError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.kernel.record import (
    RecordError,
    convert_to_record,
    is_network_source,
    read_stamp,
    record_version,
)
from pypsa_app.backend.kernel.record_views import record_info
from pypsa_app.backend.kernel.workdir import (
    ScannedRecord,
    ScannedSource,
    SourceVerdict,
    set_source_verdict,
)
from pypsa_app.backend.schemas.network import NetworkDetail, NetworkEntry

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project, ProjectRole, Run

logger = logging.getLogger(__name__)

INTERRUPTED_DETAIL = "conversion did not complete"
_UNREADABLE_DETAIL = "the network file could not be read"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class NetworkNotDeletableError(DomainError):
    """The network is a workflow's or a conversion's output, not an upload."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__(
            "Only an uploaded network can be deleted; this one is regenerated "
            "from its source file or by a workflow"
        )


@dataclass
class NetworkListing:
    """The listing, and the sources it found due that nothing is converting yet."""

    entries: list[NetworkEntry] = field(default_factory=list)
    to_queue: list[ScannedSource] = field(default_factory=list)


def _ready_entry(record: ScannedRecord) -> NetworkEntry:
    stamp = record.stamp
    return NetworkEntry(
        path=record.path,
        state="ready",
        name=(stamp.name if stamp else "") or PurePosixPath(record.path).stem,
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


def _is_due(source: ScannedSource, record: ScannedRecord | None) -> bool:
    """Whether the record is missing or was converted from another stat.

    A record the app did not write (no stamp) is a workflow's own output and is
    never replaced.
    """
    if record is None:
        return True
    stamp = record.stamp
    if stamp is None:
        return False
    return stamp.source_size != source.size or stamp.source_mtime_ns != source.mtime_ns


def scan_project_networks(project: Project, *, live: bool) -> NetworkListing:
    """List the project's networks, sniffing only sources not yet judged for their stat.

    While a run is `live` its due sources list as converting but none is queued:
    the run's finalize converts them once the workdir is quiet.
    """
    scan = workdir.scan_networks(project)
    verdicts = workdir.read_network_state(project)
    records = {record.path: record for record in scan.records}
    listing = NetworkListing()
    superseded: set[str] = set()
    pending: list[NetworkEntry] = []

    claimed: set[str] = set()
    for source in scan.sources:
        record = records.get(source.record)
        conflict = source.record in claimed
        if not conflict and not _is_due(source, record):
            claimed.add(source.record)
            continue
        verdict = verdicts.get(source.path)
        if verdict and (verdict.size, verdict.mtime_ns) != (
            source.size,
            source.mtime_ns,
        ):
            verdict = None
        if verdict is None:
            if not is_network_source(
                workdir.resolve_workdir_file(project, source.path)
            ):
                set_source_verdict(
                    project,
                    source.path,
                    SourceVerdict(
                        size=source.size, mtime_ns=source.mtime_ns, kind="not_network"
                    ),
                )
                continue
        elif verdict.kind == "not_network":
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
        if verdict is not None:
            pending.append(
                _pending_entry(source, "failed", path=path, error=verdict.detail)
            )
        else:
            pending.append(_pending_entry(source, "converting", path=path))
            if not live:
                listing.to_queue.append(source)

    ready = [_ready_entry(r) for r in scan.records if r.path not in superseded]
    listing.entries = sorted([*ready, *pending], key=lambda entry: entry.path)
    return listing


def _started_ns(run: Run | None) -> int | None:
    if run is None or run.started_at is None:
        return None
    started = run.started_at.replace(tzinfo=UTC)
    return (started - _EPOCH) // timedelta(microseconds=1) * 1000


def convert_project_source(
    project: Project, source_rel: str, *, run: Run | None = None
) -> None:
    """Convert one source file into its record next to it, or record why it failed.

    A conversion that cannot read the file leaves a `failed` verdict for its
    current stat and removes any stale record, so a ready record always matches
    its source. The producing run is stamped only when the file was written
    after the run started, so a source that predates it is not credited to it.
    """
    source = workdir.resolve_workdir_file(project, source_rel)
    try:
        stat = source.stat()
    except OSError:
        return
    workdir.exclude_records(project)
    run_id = run.id if run and stat.st_mtime_ns >= (_started_ns(run) or 0) else None
    try:
        convert_to_record(
            source,
            workdir.record_dest(project, source_rel),
            staging_root=workdir.conversion_staging_root(project),
            origin="converted",
            source_path=source_rel,
            run_id=run_id,
            display_name=PurePosixPath(source_rel).name,
            replace=True,
        )
    except (RecordError, OSError) as exc:
        logger.warning(
            "Network conversion failed",
            extra={"project_id": str(project.id), "source_path": source_rel},
            exc_info=True,
        )
        detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
        workdir.discard_record(project, source_rel)
        set_source_verdict(
            project,
            source_rel,
            SourceVerdict(
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
                kind="failed",
                detail=detail,
            ),
        )
        return
    set_source_verdict(project, source_rel, None)


def convert_due(project: Project, *, run: Run | None = None) -> None:
    """Convert every source the workdir holds that is new or changed, in place."""
    for source in scan_project_networks(project, live=False).to_queue:
        convert_project_source(project, source.path, run=run)


def mark_interrupted(project: Project, source: ScannedSource) -> None:
    """Fail a source whose conversion ended without producing its record.

    A record that has meanwhile caught up with the source means the conversion
    finished after all, and nothing is marked.
    """
    if workdir.record_matches(project, source):
        return
    set_source_verdict(
        project,
        source.path,
        SourceVerdict(
            size=source.size,
            mtime_ns=source.mtime_ns,
            kind="failed",
            detail=INTERRUPTED_DETAIL,
        ),
    )


def require_network(project: Project, path: str) -> Path:
    """The record directory at `path`, or `NetworkNotFoundError`."""
    return workdir.network_record_dir(project, path)


def optional_network(project: Project, path: str) -> Path | None:
    """`require_network`, with `None` for a path that is no record."""
    try:
        return require_network(project, path)
    except NotFoundError:
        return None


def run_networks(project: Project, run_id: UUID) -> list[NetworkEntry]:
    """The ready networks whose record was stamped as produced by `run_id`."""
    return [
        _ready_entry(record)
        for record in workdir.scan_networks(project).records
        if record.stamp is not None and record.stamp.run_id == str(run_id)
    ]


def network_detail(project: Project, path: str, role: ProjectRole) -> NetworkDetail:
    """The ready network at `path` with the headline facts its record carries."""
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    entry = _ready_entry(
        ScannedRecord(path, stamp, record_version(record_dir)),
    )
    info = record_info(record_dir)
    meta = info["meta"]
    tags = meta.get("tags") if meta else None
    return NetworkDetail(
        **entry.model_dump(),
        rename_note=stamp.rename_note if stamp else None,
        dimensions=info["dimensions"],
        components_count=info["components_count"],
        meta=meta,
        facets=info["facets"],
        tags=tags if isinstance(tags, list) else None,
        effective_role=role,
    )


def delete_network(project: Project, path: str) -> str:
    """Remove the uploaded network's record at `path`, returning its name."""
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None or stamp.origin != "upload":
        raise NetworkNotDeletableError
    workdir.delete_network_record(project, path)
    return PurePosixPath(path).stem
