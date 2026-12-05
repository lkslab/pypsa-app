"""Snapshots: versioned file sets of a project's workdir, held as pointer rows."""

import uuid
from datetime import datetime
from posixpath import normpath

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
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
        "base_version": snapshot.base_version,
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


def _lock_project(db: Session, project_id: uuid.UUID) -> Project:
    project = db.scalar(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    if project is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    return project


def publish_snapshot(
    db: Session, bucket: Bucket, project_id: uuid.UUID, body: SnapshotPublish
) -> SnapshotPublished:
    """Record ``body`` as the project's next snapshot, first writer wins, a replay
    answers ``written=False``."""
    if body.version is None:
        msg = "publish_snapshot needs a version"
        raise UnprocessableError(msg)
    _check_files(body.files)
    project = _lock_project(db, project_id)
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

    try:
        _write_snapshot(
            db,
            bucket,
            project,
            body,
            git=body,
            files=body.files,
            version=body.version,
            base_version=body.version - 1,
        )
    except IntegrityError:
        # A concurrent writer took the version.
        taken = _header(db, project_id, body.version)
        if taken is not None and _same(db, taken, body):
            return SnapshotPublished(version=body.version, written=False)
        raise _conflict() from None
    return SnapshotPublished(version=body.version, written=True)


def _write_snapshot(  # noqa: PLR0913 one writer for both commit paths
    db: Session,
    bucket: Bucket,
    project: Project,
    body: SnapshotPublish,
    *,
    git: "SnapshotPublish | StoreSnapshot",
    files: list[SnapshotFile],
    version: int,
    base_version: int,
) -> None:
    """Insert ``version`` with ``files``, point the project at it, flag the run and
    write the index. An ``IntegrityError`` means the version was taken."""
    _check_blobs(bucket, files, git.bundle_hash)
    snapshot = StoreSnapshot(
        project_id=project.id,
        version=version,
        base_version=base_version,
        bundle_hash=git.bundle_hash,
        refs_digest=git.refs_digest,
        origin_url=git.origin_url,
        pinned_ref=git.pinned_ref,
        run_id=body.run_id,
        message_id=body.message_id,
        cause=SnapshotCause(body.cause),
    )
    db.add(snapshot)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise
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
        for f in files
    )
    project.snapshot_version = version
    _mark_published(db, project.id, body.run_id)
    try:
        db.flush()
        _publish_index(bucket, snapshot, files)
        db.commit()
    except UnavailableError:
        db.rollback()
        raise


def _mark_published(
    db: Session, project_id: uuid.UUID, run_id: uuid.UUID | None
) -> None:
    """Flag ``run_id`` published, only when it belongs to ``project_id``."""
    if run_id is None:
        return
    db.execute(
        update(Run)
        .where(Run.id == run_id, Run.project_id == project_id)
        .values(published=True)
    )


def _merge(
    base: dict[str, SnapshotFile],
    current: dict[str, SnapshotFile],
    proposal: dict[str, SnapshotFile],
) -> dict[str, SnapshotFile]:
    """Per path: what the proposal changed wins, the rest follows the hub."""

    def same(a: SnapshotFile | None, b: SnapshotFile | None) -> bool:
        return (a is None) == (b is None) and (
            a is None or b is None or _key(a) == _key(b)
        )

    merged: dict[str, SnapshotFile] = {}
    for path in base.keys() | current.keys() | proposal.keys():
        b, c, p = base.get(path), current.get(path), proposal.get(path)
        if p is not None and not same(p, b):
            row: SnapshotFile | None = p
        elif p is None and b is not None and same(c, b):
            row = None
        else:
            row = c
        if row is not None:
            merged[path] = row
    return merged


def _write_merged(
    db: Session,
    bucket: Bucket,
    project: Project,
    body: SnapshotPublish,
    git: "SnapshotPublish | StoreSnapshot",
    files: list[SnapshotFile],
    *,
    base_version: int,
) -> int:
    """Insert the next version with ``files``, flag the run and write the index."""
    version = (project.snapshot_version or 0) + 1
    _write_snapshot(
        db,
        bucket,
        project,
        body,
        git=git,
        files=files,
        version=version,
        base_version=base_version,
    )
    return version


def _check_run_may_propose(db: Session, run_id: uuid.UUID) -> None:
    """Refuse a run that is neither live nor waiting on its proposal."""
    run = db.get(Run, run_id)
    if run is None or not (
        run.status in (RunStatus.QUEUED, RunStatus.RUNNING) or run.published is False
    ):
        msg = "the run token's run is neither live nor pending publish"
        raise ForbiddenError(msg)


def commit_proposal(
    db: Session,
    bucket: Bucket,
    project_id: uuid.UUID,
    body: SnapshotPublish,
    *,
    caller_run_id: uuid.UUID | None,
) -> SnapshotPublished:
    """Merge a site's proposal into the project's current snapshot by path
    ownership and commit the result as the next version.

    A replay of a run id that already has a version, and a merge that changes
    nothing, answer ``written=False``. A run's ``published`` flag is set either way.
    A run token proposes only for a live run or a terminal run whose ``published``
    is False.
    """
    if body.base_version is None:
        msg = "commit_proposal needs a base_version"
        raise UnprocessableError(msg)
    _check_files(body.files)
    project = _lock_project(db, project_id)
    current_version = project.snapshot_version or 0
    base_version = body.base_version
    if base_version > current_version:
        msg = "base_version is ahead of the project's current version"
        raise UnprocessableError(msg)
    base_header = _header(db, project_id, base_version) if base_version else None
    if base_version and base_header is None:
        msg = "base_version names no snapshot"
        raise UnprocessableError(msg)
    if caller_run_id is not None:
        if body.run_id != caller_run_id:
            msg = "the run token belongs to another run"
            raise ForbiddenError(msg)
        if body.cause != "run":
            msg = "a run token proposes with cause run"
            raise ForbiddenError(msg)

    if body.run_id is not None:
        replay = db.scalar(
            select(StoreSnapshot).where(
                StoreSnapshot.project_id == project_id,
                StoreSnapshot.run_id == body.run_id,
            )
        )
        if replay is not None:
            _mark_published(db, project_id, body.run_id)
            db.commit()
            return SnapshotPublished(
                version=replay.version,
                written=False,
                merged=replay.base_version != replay.version - 1,
            )

    if caller_run_id is not None:
        _check_run_may_propose(db, caller_run_id)

    latest = _header(db, project_id, current_version) if current_version else None
    current_rows = {} if latest is None else {f.path: f for f in _rows(db, latest)}
    proposal = {f.path: f for f in body.files}
    merged = base_version != current_version
    git: SnapshotPublish | StoreSnapshot
    if not merged:
        rows = proposal
        git = body
    else:
        base_rows = (
            {} if base_header is None else {f.path: f for f in _rows(db, base_header)}
        )
        rows = _merge(base_rows, current_rows, proposal)
        keep_current = (
            latest is not None
            and (None if base_header is None else base_header.refs_digest)
            == body.refs_digest
        )
        git = latest if keep_current and latest is not None else body

    if latest is not None and (
        {_key(f) for f in rows.values()} == {_key(f) for f in current_rows.values()}
        and git.refs_digest == latest.refs_digest
        and git.bundle_hash == latest.bundle_hash
        and git.origin_url == latest.origin_url
        and git.pinned_ref == latest.pinned_ref
    ):
        _mark_published(db, project_id, body.run_id)
        db.commit()
        return SnapshotPublished(version=current_version, written=False, merged=merged)

    version = _write_merged(
        db,
        bucket,
        project,
        body,
        git,
        sorted(rows.values(), key=lambda f: f.path),
        base_version=base_version,
    )
    return SnapshotPublished(version=version, written=True, merged=merged)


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
        base_version=snapshot.base_version,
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


__all__ = ["commit_proposal", "current_files", "publish_snapshot", "read_snapshot"]
