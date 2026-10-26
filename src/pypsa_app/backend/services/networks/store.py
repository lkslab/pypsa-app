"""A project's networks, as the records its workdir holds.

Listing scans the workdir and doubles as the change detector: a network file
that is new or whose stat no longer matches its record's stamp is due for
conversion, a file whose header is no network is remembered and never listed,
and a conversion that failed is remembered per stat so it is not retried until
the file changes. Conversion itself goes through `convert_project_source`, the
one path finalize, registration, the scan and upload share.
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

import httpx

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    ProjectRole,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkDetail, NetworkEntry
from pypsa_app.backend.services.access.policy import require, resolved_role
from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.services.networks.verdicts import (
    db_clock,
    prune_verdicts,
    read_verdicts,
    set_verdict,
)
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.uploads import (
    max_upload_bytes,
    stream_to_file_with_limit,
)
from pypsa_app.backend.utils.validation import validate_external_url
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import tree as workdir_tree
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.networks import ScannedRecord, ScannedSource
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    RECORD_FORMAT,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    convert_to_record,
    is_network_source,
    read_stamp,
    record_version,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

INTERRUPTED_DETAIL = "conversion did not complete"
_UNREADABLE_DETAIL = "the network file could not be read"
# Wait before the next attempt, indexed by the attempts made so far; a source
# that fails transiently `MAX_CONVERSION_ATTEMPTS` times fails for good.
CONVERSION_RETRY_DELAYS = (60.0, 300.0)
MAX_CONVERSION_ATTEMPTS = 3
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# A record younger than this is never swept as an orphan: an upload publishes its
# record a moment before its source is renamed into place.
ORPHAN_GRACE_SECONDS = 60.0


@dataclass
class NetworkListing:
    """The listing, and the sources it found due that nothing is converting yet."""

    entries: list[NetworkEntry] = field(default_factory=list)
    to_queue: list[ScannedSource] = field(default_factory=list)
    # Records whose source is gone, left out of `entries` and removed by `drop_orphans`.
    orphans: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


def _display_name(stamp: ConversionStamp | None, path: str) -> str:
    return (stamp.name if stamp else "") or PurePosixPath(path).stem


def _ready_entry(record: ScannedRecord) -> NetworkEntry:
    stamp = record.stamp
    return NetworkEntry(
        path=record.path,
        state="ready",
        name=_display_name(stamp, record.path),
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
    return (
        stamp.format != RECORD_FORMAT
        or stamp.source_size != source.size
        or stamp.source_mtime_ns != source.mtime_ns
    )


def _is_orphan(
    record: ScannedRecord, sources: set[str], source_records: set[str]
) -> bool:
    """Whether the app converted `record` from a source that is gone.

    A stamp naming no source counts when no source converts to the record's
    path either (a stamp too damaged to name one is not a gone source). A
    record without a stamp is a workflow's own output and never is one.
    """
    stamp = record.stamp
    if stamp is None:
        return False
    if time.time() - int(record.version) / 1e9 < ORPHAN_GRACE_SECONDS:
        return False
    if stamp.source_path is None:
        return record.path not in source_records
    return stamp.source_path not in sources


def scan_project_networks(
    db: Session, project: Project, *, live: bool
) -> NetworkListing:
    """List the project's networks, sniffing only sources not yet judged for their stat.

    While a run is `live` its due sources list as converting but none is queued:
    the run's finalize converts them once the workdir is quiet.
    """
    scan = workdir_networks.scan_networks(project)
    verdicts = read_verdicts(db, project)
    records = {record.path: record for record in scan.records}
    listing = NetworkListing(sources={source.path for source in scan.sources})
    source_records = {source.record for source in scan.sources}
    listing.orphans = [
        r.path for r in scan.records if _is_orphan(r, listing.sources, source_records)
    ]
    superseded: set[str] = set(listing.orphans)
    pending: list[NetworkEntry] = []

    claimed: set[str] = set()
    now = db_clock(db)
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
                workdir_tree.resolve_workdir_file(project, source.path)
            ):
                set_verdict(
                    db,
                    project,
                    source.path,
                    NetworkSourceVerdict(
                        size=source.size,
                        mtime_ns=source.mtime_ns,
                        kind=VerdictKind.NOT_NETWORK,
                    ),
                )
                continue
        elif verdict.kind is VerdictKind.NOT_NETWORK:
            continue
        retry = verdict is not None and verdict.transient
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
        if verdict is not None and not retry:
            pending.append(
                _pending_entry(source, "failed", path=path, error=verdict.detail)
            )
        else:
            pending.append(_pending_entry(source, "converting", path=path))
            due = verdict is None or verdict.retry_at is None or verdict.retry_at <= now
            if not live and due:
                listing.to_queue.append(source)

    ready = [_ready_entry(r) for r in scan.records if r.path not in superseded]
    listing.entries = sorted([*ready, *pending], key=lambda entry: entry.path)
    return listing


def drop_orphans(db: Session, project: Project, listing: NetworkListing) -> None:
    """Remove the records whose source is gone, and the verdicts of sources gone.

    Only for a project no run is live on: a run may be about to write the
    source a record still waits for.
    """
    for rel in listing.orphans:
        workdir_networks.discard_orphan_record(project, rel)
    prune_verdicts(db, project, listing.sources)


def _started_ns(run: Run | None) -> int | None:
    if run is None or run.started_at is None:
        return None
    started = run.started_at.replace(tzinfo=UTC)
    return (started - _EPOCH) // timedelta(microseconds=1) * 1000


def _attempts_made(
    verdict: NetworkSourceVerdict | None, size: int, mtime_ns: int
) -> int:
    """Transient attempts already recorded for this stat of the source."""
    if verdict is None or (verdict.size, verdict.mtime_ns) != (size, mtime_ns):
        return 0
    return verdict.attempts if verdict.transient else 0


def _known_origin(db: Session, project: Project, rel: str) -> SourceOrigin:
    """The origin of the source's record, or the one its failure verdict kept.

    A failed conversion discards the stamped record, so the verdict carries the
    origin for the retry.
    """
    verdict = read_verdicts(db, project).get(rel)
    if verdict is not None and verdict.origin is SourceOrigin.UPLOAD:
        return SourceOrigin.UPLOAD
    existing = read_stamp(workdir_networks.record_dest(project, rel))
    if existing and existing.origin == "upload":
        return SourceOrigin.UPLOAD
    return SourceOrigin.CONVERTED


def _record_failure(  # noqa: PLR0913
    db: Session,
    project: Project,
    rel: str,
    *,
    size: int,
    mtime_ns: int,
    detail: str,
    transient: bool,
    origin: SourceOrigin,
) -> None:
    """Write the verdict for a failed conversion of the source at this stat.

    A transient failure schedules a retry, counting the attempts already made
    on this stat; the last allowed attempt, or a permanent failure, is final.
    The write is skipped when another writer recorded an attempt meanwhile, so
    one failure is never counted twice.
    """
    made = _attempts_made(read_verdicts(db, project).get(rel), size, mtime_ns)
    attempts = made + 1
    transient = transient and attempts < MAX_CONVERSION_ATTEMPTS
    set_verdict(
        db,
        project,
        rel,
        NetworkSourceVerdict(
            size=size,
            mtime_ns=mtime_ns,
            kind=VerdictKind.FAILED,
            detail=f"{detail}; it will be retried" if transient else detail,
            transient=transient,
            attempts=attempts,
            retry_at=(
                db_now(timedelta(seconds=CONVERSION_RETRY_DELAYS[attempts - 1]))
                if transient
                else None
            ),
            origin=origin,
        ),
        only_if=lambda stored: _attempts_made(stored, size, mtime_ns) == made,
    )


def convert_project_source(
    project: Project, source_rel: str, *, run: Run | None = None
) -> None:
    """Convert one source file into its record next to it, or record why it failed.

    A conversion that cannot read the file leaves a `failed` verdict for its
    current stat and removes any stale record, so a ready record always matches
    its source. The producing run is stamped only when the file was written
    after the run started, so a source that predates it is not credited to it.
    """
    source = workdir_tree.resolve_workdir_file(project, source_rel)
    try:
        stat = source.stat()
    except OSError:
        return
    workdir_networks.exclude_records(project)
    with new_session() as db:
        origin = _known_origin(db, project, source_rel)
    run_id = run.id if run and stat.st_mtime_ns >= (_started_ns(run) or 0) else None
    try:
        convert_to_record(
            source,
            workdir_networks.record_dest(project, source_rel),
            staging_root=workdir_networks.conversion_staging_root(project),
            origin=origin.value,
            source_path=source_rel,
            run_id=run_id,
            display_name=PurePosixPath(source_rel).name,
            replace=True,
        )
    except (UnprocessableError, UnavailableError, OSError) as exc:
        logger.warning(
            "Network conversion failed",
            extra={"project_id": str(project.id), "source_path": source_rel},
            exc_info=True,
        )
        detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
        workdir_networks.discard_record(project, source_rel)
        transient = isinstance(exc, UnavailableError | OSError)
        with new_session() as db:
            _record_failure(
                db,
                project,
                source_rel,
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
                detail=detail,
                transient=transient,
                origin=origin,
            )
        return
    with new_session() as db:
        set_verdict(db, project, source_rel, None)


def convert_due(project: Project, *, run: Run | None = None) -> None:
    """Convert every source the workdir holds that is new or changed, in place."""
    with new_session() as db:
        to_queue = scan_project_networks(db, project, live=False).to_queue
    for source in to_queue:
        convert_project_source(project, source.path, run=run)


def mark_interrupted(project: Project, source: ScannedSource) -> None:
    """Fail, for a retry, a source whose conversion ended without its record.

    A record that has meanwhile caught up with the source means the conversion
    finished after all, and nothing is marked.
    """
    if workdir_networks.record_matches(project, source):
        return
    with new_session() as db:
        _record_failure(
            db,
            project,
            source.path,
            size=source.size,
            mtime_ns=source.mtime_ns,
            detail=INTERRUPTED_DETAIL,
            transient=True,
            origin=_known_origin(db, project, source.path),
        )


def require_network(project: Project, path: str) -> Path:
    """The record directory at `path`, or `NotFoundError`."""
    return workdir_networks.network_record_dir(project, path)


def optional_network(project: Project, path: str) -> Path | None:
    """`require_network`, with `None` for a path that is no record."""
    try:
        return require_network(project, path)
    except NotFoundError:
        return None


def network_name(record_dir: Path, path: str) -> str:
    """The display name of the record at `path`, the one the listing shows."""
    return _display_name(read_stamp(record_dir), path)


def run_networks(project: Project, run_id: UUID) -> list[NetworkEntry]:
    """The ready networks whose record was stamped as produced by `run_id`."""
    return [
        _ready_entry(record)
        for record in workdir_networks.scan_networks(project).records
        if record.stamp is not None and record.stamp.run_id == str(run_id)
    ]


def network_detail(
    db: Session, project: Project, path: str, access: Access
) -> NetworkDetail:
    """The network at `path` with the headline facts its record carries.

    Its state is the one the listing shows for the path, so a record whose
    source changed reads as converting and a failed re-conversion as failed.
    """
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    entry = _ready_entry(
        ScannedRecord(path, stamp, record_version(record_dir)),
    )
    listed = next(
        (
            item
            for item in scan_project_networks(db, project, live=False).entries
            if item.path == path
        ),
        None,
    )
    if listed is not None and listed.state != "ready":
        entry = entry.model_copy(update={"state": listed.state, "error": listed.error})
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
        effective_role=resolved_role(access),
    )


def delete_network(access: Access, path: str) -> MessageResponse:
    """Remove the uploaded network's record at `path`."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None or stamp.origin != "upload":
        msg = (
            "Only an uploaded network can be deleted; this one is regenerated "
            "from its source file or by a workflow"
        )
        raise ConflictError(msg)
    # Source first: a failed unlink leaves a record-less source the sweep never
    # sees, but a record deleted ahead of it would resurrect as a converted one.
    if stamp.source_path and workdir_networks.record_rel_for(stamp.source_path) == path:
        workdir_uploads.remove_source(project, stamp.source_path)
    # A sweep that got there first leaves the delete done all the same.
    with contextlib.suppress(NotFoundError):
        workdir_networks.delete_network_record(project, path)
    name = PurePosixPath(path).stem
    return MessageResponse(message=f"Network {name} deleted successfully")


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of `filename`, lowercased, or an `UnprocessableError`.

    pypsa picks its reader off the file name, so the suffix has to survive the
    trip through a staged path, and it matches it case-sensitively, hence the
    lowercasing here rather than at the comparison.
    """
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {ACCEPTED_SOURCE_SUFFIXES} files are accepted"
        raise UnprocessableError(msg)
    return suffix


def check_source_url(scheme: str, path: str | None) -> str:
    """Refuse a non-http(s) scheme, then a path whose suffix is no source format.

    Returns the file name the URL's path ends in.
    """
    if scheme not in {"http", "https"}:
        msg = "URL must use http or https"
        raise UnprocessableError(msg)
    name = PurePosixPath(path or "").name
    check_source_suffix(name)
    return workdir_uploads.check_ingest_name(name)


def stage_upload_file(
    db: Session,
    access: Access,
    filename: str,
    chunks: Iterable[bytes],
) -> str:
    """Receive an uploaded file into the project's staging and return its upload id.

    The suffix is checked and a live run refuses the upload before any byte is
    written. A failed receive takes the staging back down.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    name = PurePosixPath(filename).name
    check_source_suffix(name)
    workdir_uploads.check_ingest_name(name)
    require_workdir_writable(db, project)
    upload_id, path = workdir_uploads.stage_upload(project, name)
    try:
        stream_to_file_with_limit(chunks, path, max_upload_bytes())
    except Exception:
        workdir_uploads.drop_staged_upload(project, upload_id)
        raise
    return upload_id


def stage_upload_url(db: Session, access: Access, url: str) -> str:
    """Open an empty staging for the file `url` names and return its upload id."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    try:
        validate_external_url(url)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc
    parsed = httpx.URL(url)
    name = check_source_url(parsed.scheme, parsed.path)
    require_workdir_writable(db, project)
    upload_id, _path = workdir_uploads.stage_upload(project, name)
    return upload_id


def download_upload(project: Project, upload_id: str, url: str) -> None:
    """Download `url` into the staged upload, refusing redirects and oversize bodies."""
    validate_external_url(url)
    max_bytes = max_upload_bytes()
    path = workdir_uploads.staged_upload_path(project, upload_id)
    timeout = httpx.Timeout(connect=10, read=30, write=None, pool=5)
    with httpx.stream("GET", url, follow_redirects=False, timeout=timeout) as resp:
        if resp.is_redirect:
            msg = "URL returned a redirect. Provide a direct download link."
            raise UnprocessableError(msg)
        if resp.is_error:
            msg = f"The remote server answered {resp.status_code}"
            raise UnprocessableError(msg)
        content_length = resp.headers.get("content-length")
        if content_length and int(content_length) > max_bytes:
            msg = f"Remote file too large. Maximum: {settings.max_upload_size_mb} MB"
            raise UnprocessableError(msg)
        stream_to_file_with_limit(resp.iter_bytes(), path, max_bytes)


def convert_upload(project: Project, upload_id: str) -> dict[str, str | None]:
    """Convert the staged upload into the next free `networks/<stem>.record`.

    The source is kept next to its record as `networks/<stem><suffix>`, from
    then on an ordinary scanned source. A name taken meanwhile moves on to the
    next free one. The staging goes whether this succeeds or not, and a failed
    conversion takes the placed source with it. The source stays hidden
    until its record is published.
    """
    staged = workdir_uploads.staged_upload_path(project, upload_id)
    filename = staged.name
    workdir_networks.exclude_records(project)
    try:
        while True:
            # The staging-time check can be stale after a slow download or queued flow.
            with new_session() as db:
                require_workdir_writable(db, project)
            rel = workdir_uploads.upload_record_rel(project, filename)
            source_rel = workdir_uploads.upload_source_rel(rel, filename)
            # Hidden until the record is out, so no scan queues it meanwhile.
            placed = workdir_uploads.place_upload_source(
                project, staged, source_rel, link=True
            )
            try:
                stamp = convert_to_record(
                    placed,
                    workdir_uploads.upload_record_dest(project, rel),
                    staging_root=workdir_networks.conversion_staging_root(project),
                    origin="upload",
                    source_path=source_rel,
                    run_id=None,
                    display_name=filename,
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
            return {"path": rel, "rename_note": stamp.rename_note}
    finally:
        workdir_uploads.drop_staged_upload(project, upload_id)
