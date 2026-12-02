"""Snapshots: versioned file sets of a project's workdir, held as pointer rows."""

import uuid
from datetime import datetime
from posixpath import normpath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    SnapshotCause,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreTier,
)
from pypsa_app.backend.schemas.store import (
    SnapshotFile,
    SnapshotPublish,
    SnapshotPublished,
    SnapshotResponse,
)
from pypsa_app.backend.services.store import index
from runner.plugin.pypsa_app_snapshot.rules import is_excluded

_FileKey = tuple[str, str, int, int | None, int | None]


class SnapshotConflictError(ConflictError):
    """The proposed version is taken by other content or is not the next one."""

    code = ErrorCode.SNAPSHOT_CONFLICT


def _check_path(path: str) -> None:
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or normpath(path) != path
        or {".", ".."} & set(path.split("/"))
    ):
        msg = f"invalid snapshot path {path!r}"
        raise UnprocessableError(msg)
    if is_excluded(path):
        msg = f"excluded snapshot path {path!r}"
        raise UnprocessableError(msg)


def _check_files(files: list[SnapshotFile]) -> None:
    paths = [f.path for f in files]
    if len(set(paths)) != len(paths):
        msg = "duplicate paths"
        raise UnprocessableError(msg)
    for path in paths:
        _check_path(path)


def _check_blobs(
    bucket: Bucket, files: list[SnapshotFile], bundle_hash: str | None
) -> None:
    stored: dict[str, int | None] = {}
    bad = []
    try:
        for f in files:
            if f.hash not in stored:
                stored[f.hash] = bucket.head_blob(f.hash)
            if stored[f.hash] != f.size:
                bad.append(f.path)
        bundle_missing = (
            bundle_hash is not None and bucket.head_blob(bundle_hash) is None
        )
    except BucketUnavailableError as exc:
        msg = "the bucket is unavailable"
        raise UnavailableError(msg) from exc
    if bad:
        msg = f"the bucket lacks these blobs at the stated size: {sorted(bad)}"
        raise UnprocessableError(msg)
    if bundle_missing:
        msg = f"the bucket lacks the bundle blob: {bundle_hash}"
        raise UnprocessableError(msg)


def _key(f: SnapshotFile) -> _FileKey:
    return (f.path, f.hash, f.size, f.mtime_ns, f.mode)


def _header(db: Session, project_id: uuid.UUID, version: int) -> StoreSnapshot | None:
    return db.scalar(
        select(StoreSnapshot).where(
            StoreSnapshot.project_id == project_id, StoreSnapshot.version == version
        )
    )


def _rows(db: Session, snapshot: StoreSnapshot) -> list[SnapshotFile]:
    rows = db.scalars(
        select(StorePointer)
        .where(
            StorePointer.namespace == StoreNamespace.SNAPSHOT,
            StorePointer.snapshot_id == snapshot.id,
        )
        .order_by(StorePointer.key)
    )
    return [
        SnapshotFile(
            path=r.key, hash=r.hash, size=r.size, mtime_ns=r.mtime_ns, mode=r.mode
        )
        for r in rows
    ]


def _same(db: Session, snapshot: StoreSnapshot, body: SnapshotPublish) -> bool:
    return snapshot.refs_digest == body.refs_digest and {
        _key(f) for f in _rows(db, snapshot)
    } == {_key(f) for f in body.files}


def _conflict() -> SnapshotConflictError:
    return SnapshotConflictError("the version holds a different snapshot")


def _publish_index(
    bucket: Bucket, snapshot: StoreSnapshot, files: list[SnapshotFile]
) -> None:
    header = {
        "project_id": str(snapshot.project_id),
        "version": snapshot.version,
        "bundle_hash": snapshot.bundle_hash,
        "refs_digest": snapshot.refs_digest,
        "origin_url": snapshot.origin_url,
        "pinned_ref": snapshot.pinned_ref,
        "run_id": None if snapshot.run_id is None else str(snapshot.run_id),
        "message_id": (
            None if snapshot.message_id is None else str(snapshot.message_id)
        ),
        "cause": snapshot.cause.value,
        "created_at": _iso(snapshot.created_at),
    }
    try:
        index.write_snapshot_index(bucket, header, [f.model_dump() for f in files])
    except BucketUnavailableError as exc:
        msg = "the bucket is unreachable"
        raise UnavailableError(msg) from exc


def _iso(value: datetime) -> str:
    return value.isoformat()


def publish_snapshot(
    db: Session, bucket: Bucket, project_id: uuid.UUID, body: SnapshotPublish
) -> SnapshotPublished:
    """Record ``body`` as the project's next snapshot, first writer wins, a replay
    answers ``written=False``."""
    _check_files(body.files)
    project = db.scalar(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    if project is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    current = project.snapshot_version or 0

    existing = _header(db, project_id, body.version)
    if existing is not None:
        if _same(db, existing, body):
            return SnapshotPublished(version=body.version, written=False)
        raise _conflict()
    if body.version != current + 1:
        raise _conflict()
    latest = _header(db, project_id, current) if current else None
    if latest is not None and _same(db, latest, body):
        return SnapshotPublished(version=current, written=False)

    _check_blobs(bucket, body.files, body.bundle_hash)
    snapshot = StoreSnapshot(
        project_id=project_id,
        version=body.version,
        bundle_hash=body.bundle_hash,
        refs_digest=body.refs_digest,
        origin_url=body.origin_url,
        pinned_ref=body.pinned_ref,
        run_id=body.run_id,
        message_id=body.message_id,
        cause=SnapshotCause(body.cause),
    )
    db.add(snapshot)
    try:
        db.flush()
    except IntegrityError:
        # A concurrent writer took the version.
        db.rollback()
        taken = _header(db, project_id, body.version)
        if taken is not None and _same(db, taken, body):
            return SnapshotPublished(version=body.version, written=False)
        raise _conflict() from None
    db.add_all(
        StorePointer(
            tier=StoreTier.PUBLIC,
            namespace=StoreNamespace.SNAPSHOT,
            snapshot_id=snapshot.id,
            key=f.path,
            hash=f.hash,
            size=f.size,
            mtime_ns=f.mtime_ns,
            mode=f.mode,
            producer_run_id=body.run_id,
        )
        for f in body.files
    )
    project.snapshot_version = body.version
    try:
        db.flush()
        _publish_index(bucket, snapshot, body.files)
        db.commit()
    except UnavailableError:
        db.rollback()
        raise
    return SnapshotPublished(version=body.version, written=True)


def read_snapshot(
    db: Session, project_id: uuid.UUID, version: int | None
) -> SnapshotResponse:
    """A snapshot with its files, the current one when ``version`` is None."""
    if version is None:
        version = db.scalar(
            select(Project.snapshot_version).where(Project.id == project_id)
        )
    snapshot = None if version is None else _header(db, project_id, version)
    if snapshot is None:
        msg = "no such snapshot"
        raise NotFoundError(msg)
    return SnapshotResponse(
        project_id=project_id,
        version=snapshot.version,
        bundle_hash=snapshot.bundle_hash,
        refs_digest=snapshot.refs_digest,
        origin_url=snapshot.origin_url,
        pinned_ref=snapshot.pinned_ref,
        run_id=snapshot.run_id,
        message_id=snapshot.message_id,
        cause=snapshot.cause.value,
        created_at=snapshot.created_at,
        files=_rows(db, snapshot),
    )


def current_files(db: Session, project_id: uuid.UUID) -> dict[str, SnapshotFile]:
    """The files of the current snapshot by path, empty before the first."""
    try:
        files = read_snapshot(db, project_id, None).files
    except NotFoundError:
        return {}
    return {f.path: f for f in files}


__all__ = ["current_files", "publish_snapshot", "read_snapshot"]
