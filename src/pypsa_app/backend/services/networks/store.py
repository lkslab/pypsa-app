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

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError, NotFoundError, UnsupportedSourceError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.kernel.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    RECORD_FORMAT,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    RecordError,
    TransientRecordError,
    convert_to_record,
    is_network_source,
    read_stamp,
    record_version,
)
from pypsa_app.backend.kernel.workdir import (
    NetworkNotFoundError,
    ScannedRecord,
    ScannedSource,
    SourceVerdict,
    set_source_verdict,
)
from pypsa_app.backend.policy import resolved_role
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkDetail, NetworkEntry
from pypsa_app.backend.services.networks.currency import workflow_currency
from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.uploads import (
    max_upload_bytes,
    stream_to_file_with_limit,
)
from pypsa_app.backend.utils.validation import validate_external_url

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run
    from pypsa_app.backend.policy import Access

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
    # Records whose source is gone, left out of `entries` and removed by `drop_orphans`.
    orphans: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


def _display_name(stamp: ConversionStamp | None, path: str) -> str:
    return (stamp.name if stamp else "") or PurePosixPath(path).stem


def _role(
    stamp: ConversionStamp | None, path: str
) -> Literal["scenario", "intermediate"] | None:
    """A run's record is a scenario network when the run named it (a
    scenario's own name, or a pathway horizon's file name), else an
    intermediate; no run, no role. A record stamped before the stamp said
    who named it counts as named when its name differs from the file's."""
    if stamp is None or not stamp.run_id:
        return None
    named = (
        bool(stamp.name) and stamp.name != PurePosixPath(path).stem
        if stamp.named is None
        else stamp.named
    )
    return "scenario" if named else "intermediate"


def _ready_entry(record: ScannedRecord) -> NetworkEntry:
    stamp = record.stamp
    return NetworkEntry(
        path=record.path,
        state="ready",
        name=_display_name(stamp, record.path),
        run_id=UUID(stamp.run_id) if stamp and stamp.run_id else None,
        role=_role(stamp, record.path),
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


def scan_project_networks(project: Project, *, live: bool) -> NetworkListing:
    """List the project's networks, sniffing only sources not yet judged for their stat.

    While a run is `live` its due sources list as converting but none is queued:
    the run's finalize converts them once the workdir is quiet.
    """
    scan = workdir.scan_networks(project)
    verdicts = workdir.read_network_state(project)
    records = {record.path: record for record in scan.records}
    listing = NetworkListing(sources={source.path for source in scan.sources})
    source_records = {source.record for source in scan.sources}
    listing.orphans = [
        r.path for r in scan.records if _is_orphan(r, listing.sources, source_records)
    ]
    superseded: set[str] = set(listing.orphans)
    pending: list[NetworkEntry] = []

    claimed: set[str] = set()
    now = time.time()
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


def drop_orphans(project: Project, listing: NetworkListing) -> None:
    """Remove the records whose source is gone, and the verdicts of sources gone.

    Only for a project no run is live on: a run may be about to write the
    source a record still waits for.
    """
    for rel in listing.orphans:
        workdir.discard_orphan_record(project, rel)
    workdir.prune_network_state(project, listing.sources)


def _started_ns(run: Run | None) -> int | None:
    if run is None or run.started_at is None:
        return None
    started = run.started_at.replace(tzinfo=UTC)
    return (started - _EPOCH) // timedelta(microseconds=1) * 1000


def _attempts_made(verdict: SourceVerdict | None, size: int, mtime_ns: int) -> int:
    """Transient attempts already recorded for this stat of the source."""
    if verdict is None or (verdict.size, verdict.mtime_ns) != (size, mtime_ns):
        return 0
    return verdict.attempts if verdict.transient else 0


def _known_origin(project: Project, rel: str) -> Literal["converted", "upload"]:
    """The origin of the source's record, or the one its failure verdict kept.

    A failed conversion discards the stamped record, so the verdict carries the
    origin for the retry.
    """
    verdict = workdir.read_network_state(project).get(rel)
    if verdict is not None and verdict.origin == "upload":
        return "upload"
    existing = read_stamp(workdir.record_dest(project, rel))
    return "upload" if existing and existing.origin == "upload" else "converted"


def _record_failure(
    project: Project,
    rel: str,
    *,
    size: int,
    mtime_ns: int,
    detail: str,
    transient: bool,
    origin: Literal["converted", "upload"],
) -> None:
    """Write the verdict for a failed conversion of the source at this stat.

    A transient failure schedules a retry, counting the attempts already made
    on this stat; the last allowed attempt, or a permanent failure, is final.
    The write is skipped when another writer recorded an attempt meanwhile, so
    one failure is never counted twice.
    """
    made = _attempts_made(workdir.read_network_state(project).get(rel), size, mtime_ns)
    attempts = made + 1
    transient = transient and attempts < MAX_CONVERSION_ATTEMPTS
    retry_at = (
        time.time() + CONVERSION_RETRY_DELAYS[attempts - 1] if transient else None
    )
    set_source_verdict(
        project,
        rel,
        SourceVerdict(
            size=size,
            mtime_ns=mtime_ns,
            kind="failed",
            detail=f"{detail}; it will be retried" if transient else detail,
            transient=transient,
            attempts=attempts,
            retry_at=retry_at,
            origin=origin,
        ),
        only_if=lambda stored: _attempts_made(stored, size, mtime_ns) == made,
    )


def convert_project_source(
    project: Project,
    source_rel: str,
    *,
    run: Run | None = None,
    names: Mapping[str, str] | None = None,
) -> None:
    """Convert one source file into its record next to it, or record why it failed.

    A conversion that cannot read the file leaves a `failed` verdict for its
    current stat and removes any stale record, so a ready record always matches
    its source. The producing run is stamped only when the file was written
    after the run started, so a source that predates it is not credited to it.
    `names` maps a source path to the name its record lists under (a bundle
    run's scenario networks carry their scenario's name); any other record is
    named after its network or file.
    """
    source = workdir.resolve_workdir_file(project, source_rel)
    try:
        stat = source.stat()
    except OSError:
        return
    workdir.exclude_records(project)
    origin = _known_origin(project, source_rel)
    run_id = run.id if run and stat.st_mtime_ns >= (_started_ns(run) or 0) else None
    # A workflow's output is costed in its model's currency; an upload's is unknown.
    currency = (
        workflow_currency(run.workflow if run else project.workflow_url)
        if origin == "converted"
        else None
    )
    try:
        convert_to_record(
            source,
            workdir.record_dest(project, source_rel),
            staging_root=workdir.conversion_staging_root(project),
            origin=origin,
            source_path=source_rel,
            run_id=run_id,
            display_name=PurePosixPath(source_rel).name,
            replace=True,
            name=names.get(source_rel) if names else None,
            currency=currency,
        )
    except (RecordError, OSError) as exc:
        logger.warning(
            "Network conversion failed",
            extra={"project_id": str(project.id), "source_path": source_rel},
            exc_info=True,
        )
        detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
        workdir.discard_record(project, source_rel)
        transient = isinstance(exc, TransientRecordError | OSError)
        _record_failure(
            project,
            source_rel,
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            detail=detail,
            transient=transient,
            origin=origin,
        )
        return
    set_source_verdict(project, source_rel, None)
    _queue_followups(project, workdir.record_rel_for(source_rel))


def _queue_followups(project: Project, path: str) -> None:
    """Queue the tasks a record that just finished converting is due."""
    # Imported here: the annotations task module imports this store.
    from pypsa_app.backend.tasks.annotations import (  # noqa: PLC0415
        queue_record_followups,
    )

    queue_record_followups(project, path)


def convert_due(
    project: Project,
    *,
    run: Run | None = None,
    names: Mapping[str, str] | None = None,
) -> None:
    """Convert every source the workdir holds that is new or changed, in place.

    `names` is passed on to each conversion (see `convert_project_source`).
    """
    for source in scan_project_networks(project, live=False).to_queue:
        convert_project_source(project, source.path, run=run, names=names)


def mark_interrupted(project: Project, source: ScannedSource) -> None:
    """Fail, for a retry, a source whose conversion ended without its record.

    A record that has meanwhile caught up with the source means the conversion
    finished after all, and nothing is marked.
    """
    if workdir.record_matches(project, source):
        return
    _record_failure(
        project,
        source.path,
        size=source.size,
        mtime_ns=source.mtime_ns,
        detail=INTERRUPTED_DETAIL,
        transient=True,
        origin=_known_origin(project, source.path),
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


def network_name(record_dir: Path, path: str) -> str:
    """The display name of the record at `path`, the one the listing shows."""
    return _display_name(read_stamp(record_dir), path)


def run_networks(project: Project, run_id: UUID) -> list[NetworkEntry]:
    """The ready networks whose record was stamped as produced by `run_id`."""
    return [
        _ready_entry(record)
        for record in workdir.scan_networks(project).records
        if record.stamp is not None and record.stamp.run_id == str(run_id)
    ]


def network_detail(project: Project, path: str, access: Access) -> NetworkDetail:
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
            for item in scan_project_networks(project, live=False).entries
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


def delete_network(project: Project, path: str) -> MessageResponse:
    """Remove the uploaded network's record at `path`."""
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None or stamp.origin != "upload":
        raise NetworkNotDeletableError
    # Source first: a failed unlink leaves a record-less source the sweep never
    # sees, but a record deleted ahead of it would resurrect as a converted one.
    if stamp.source_path and workdir.record_rel_for(stamp.source_path) == path:
        workdir.remove_source(project, stamp.source_path)
    # A sweep that got there first leaves the delete done all the same.
    with contextlib.suppress(NetworkNotFoundError):
        workdir.delete_network_record(project, path)
    name = PurePosixPath(path).stem
    return MessageResponse(message=f"Network {name} deleted successfully")


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of `filename`, lowercased, or an `UnsupportedSourceError`.

    pypsa picks its reader off the file name, so the suffix has to survive the
    trip through a staged path, and it matches it case-sensitively, hence the
    lowercasing here rather than at the comparison.
    """
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {ACCEPTED_SOURCE_SUFFIXES} files are accepted"
        raise UnsupportedSourceError(msg)
    return suffix


def check_source_url(scheme: str, path: str | None) -> str:
    """Refuse a non-http(s) scheme, then a path whose suffix is no source format.

    Returns the file name the URL's path ends in.
    """
    if scheme not in {"http", "https"}:
        msg = "URL must use http or https"
        raise DomainError(msg)
    name = PurePosixPath(path or "").name
    check_source_suffix(name)
    return workdir.check_ingest_name(name)


def stage_upload_file(
    db: Session,
    project: Project,
    filename: str,
    chunks: Iterable[bytes],
) -> str:
    """Receive an uploaded file into the project's staging and return its upload id.

    The suffix is checked and a live run refuses the upload before any byte is
    written. A failed receive takes the staging back down.
    """
    name = PurePosixPath(filename).name
    check_source_suffix(name)
    workdir.check_ingest_name(name)
    workdir.require_workdir_writable(db, project)
    upload_id, path = workdir.stage_upload(project, name)
    try:
        stream_to_file_with_limit(chunks, path, max_upload_bytes())
    except Exception:
        workdir.drop_staged_upload(project, upload_id)
        raise
    return upload_id


def stage_upload_url(db: Session, project: Project, url: str) -> str:
    """Open an empty staging for the file `url` names and return its upload id."""
    try:
        validate_external_url(url)
    except ValueError as exc:
        raise DomainError(str(exc), status_code=422) from exc
    parsed = httpx.URL(url)
    name = check_source_url(parsed.scheme, parsed.path)
    workdir.require_workdir_writable(db, project)
    upload_id, _path = workdir.stage_upload(project, name)
    return upload_id


def download_upload(project: Project, upload_id: str, url: str) -> None:
    """Download `url` into the staged upload, refusing redirects and oversize bodies."""
    validate_external_url(url)
    max_bytes = max_upload_bytes()
    path = workdir.staged_upload_path(project, upload_id)
    timeout = httpx.Timeout(connect=10, read=30, write=None, pool=5)
    with httpx.stream("GET", url, follow_redirects=False, timeout=timeout) as resp:
        if resp.is_redirect:
            msg = "URL returned a redirect. Provide a direct download link."
            raise DomainError(msg)
        resp.raise_for_status()
        content_length = resp.headers.get("content-length")
        if content_length and int(content_length) > max_bytes:
            msg = f"Remote file too large. Maximum: {settings.max_upload_size_mb} MB"
            raise DomainError(msg)
        stream_to_file_with_limit(resp.iter_bytes(), path, max_bytes)


def convert_upload(project: Project, upload_id: str) -> dict[str, str | None]:
    """Convert the staged upload into the next free `networks/<stem>.record`.

    The source is kept next to its record as `networks/<stem><suffix>`, from
    then on an ordinary scanned source. A name taken meanwhile moves on to the
    next free one. The staging goes whether this succeeds or not, and a failed
    conversion takes the placed source with it. The source stays hidden
    until its record is published.
    """
    staged = workdir.staged_upload_path(project, upload_id)
    filename = staged.name
    workdir.exclude_records(project)
    try:
        while True:
            # The staging-time check can be stale after a slow download or queued flow.
            with new_session() as db:
                workdir.require_workdir_writable(db, project)
            rel = workdir.upload_record_rel(project, filename)
            source_rel = workdir.upload_source_rel(rel, filename)
            # Hidden until the record is out, so no scan queues it meanwhile.
            placed = workdir.place_upload_source(project, staged, source_rel, link=True)
            try:
                stamp = convert_to_record(
                    placed,
                    workdir.upload_record_dest(project, rel),
                    staging_root=workdir.conversion_staging_root(project),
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
                workdir.publish_upload_source(project, placed, source_rel, rel)
            except FileExistsError:
                continue
            _queue_followups(project, rel)
            return {"path": rel, "rename_note": stamp.rename_note}
    finally:
        workdir.drop_staged_upload(project, upload_id)
