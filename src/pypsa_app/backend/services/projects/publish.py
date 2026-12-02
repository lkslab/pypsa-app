"""The hub as a publishing site: request rows, an in-process store, one publish.

Every change that should reach the snapshot inserts a `StorePublishRequest` and
makes sure a `publish` job is open. The job consumes the requests under the
project row lock, so no change is lost between a walk and the job's mark-done.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select, text, update

from pypsa_app.backend import jobs
from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project, Run, SnapshotCause, StorePublishRequest
from pypsa_app.backend.schemas.store import (
    SnapshotFile,
    SnapshotPublish,
    UploadChunked,
    UploadComplete,
    UploadParts,
    UploadPresent,
    UploadRequest,
)
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.services.store import snapshots, uploads
from pypsa_app.backend.services.store.snapshots import SnapshotConflictError
from pypsa_app.backend.workdir.paths import (
    content_store,
    project_dir,
    snapshot_marker,
    store_dir,
    workdir_locks_dir,
)
from runner.caching import tier_root
from runner.plugin.pypsa_app_snapshot import (
    FileRow,
    Header,
    Materialised,
    Producer,
    PublishResult,
    Snapshot,
    SnapshotConflict,
    Upload,
    materialise,
    publish,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket

logger = logging.getLogger(__name__)


class HubStore:
    """The `SnapshotStore` of the hub itself, calling the store services in-process."""

    def __init__(
        self,
        db_factory: Callable[[], AbstractContextManager[Session]],
        bucket: Bucket,
        project_id: uuid.UUID,
    ) -> None:
        self._db = db_factory
        self._bucket = bucket
        self._project_id = project_id

    def request_upload(self, hash: str, size: int) -> Upload:  # noqa: A002
        with self._db() as db:
            got = uploads.request_upload(db, UploadRequest(hash=hash, size=size))
        if isinstance(got, UploadPresent):
            return Upload("present")
        if isinstance(got, UploadChunked):
            return Upload("chunked", part_size=got.part_size)
        return Upload("single", url=got.url)

    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]:
        return uploads.request_part_urls(
            UploadParts(hash=hash, size=size, parts=parts)
        ).urls

    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None:
        with self._db() as db:
            uploads.complete_upload(
                db, UploadComplete(hash=hash, size=size, parts=parts)
            )

    def publish(self, header: Header, files: list[FileRow]) -> tuple[int, bool]:
        body = SnapshotPublish(
            version=header.version,
            bundle_hash=header.bundle_hash,
            refs_digest=header.refs_digest,
            origin_url=header.origin_url,
            pinned_ref=header.pinned_ref,
            run_id=None if header.run_id is None else uuid.UUID(header.run_id),
            message_id=None
            if header.message_id is None
            else uuid.UUID(header.message_id),
            cause=header.cause,
            files=[
                SnapshotFile(
                    path=f.path,
                    hash=f.hash,
                    size=f.size,
                    mtime_ns=f.mtime_ns,
                    mode=f.mode,
                )
                for f in files
            ],
        )
        with self._db() as db:
            try:
                done = snapshots.publish_snapshot(
                    db, self._bucket, self._project_id, body
                )
            except SnapshotConflictError as exc:
                raise SnapshotConflict(exc.detail) from exc
        return done.version, done.written

    def snapshot(self, version: int | None) -> Snapshot | None:
        with self._db() as db:
            try:
                got = snapshots.read_snapshot(db, self._project_id, version)
            except NotFoundError:
                return None
        return Snapshot(
            Header(
                version=got.version,
                bundle_hash=got.bundle_hash,
                refs_digest=got.refs_digest,
                origin_url=got.origin_url,
                pinned_ref=got.pinned_ref,
                run_id=None if got.run_id is None else str(got.run_id),
                message_id=None if got.message_id is None else str(got.message_id),
                cause=got.cause,
            ),
            [FileRow(f.path, f.hash, f.size, f.mtime_ns, f.mode) for f in got.files],
        )

    def fetch(self, digest: str, dest: Path) -> None:
        with content_store().open(digest) as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out)


def request_publish(
    db: Session,
    project_id: uuid.UUID,
    *,
    cause: str,
    run_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
) -> None:
    """Ask for the project to be snapshotted, under the project row lock the job's
    mark-done takes. The caller commits."""
    if bucket() is None:
        return
    db.scalar(select(Project.id).where(Project.id == project_id).with_for_update())
    db.add(
        StorePublishRequest(
            project_id=project_id,
            cause=SnapshotCause(cause),
            run_id=run_id,
            message_id=message_id,
        )
    )
    if run_id is not None:
        db.execute(update(Run).where(Run.id == run_id).values(published=False))
    db.flush()
    jobs.enqueue(
        db, "publish", project_id, group_key=f"project:{project_id}", wake=True
    )


def publish_project(
    project_id: uuid.UUID, *, cause: str | None = None
) -> PublishResult:
    """Publish the project's workdir as one snapshot, consuming its pending requests."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415

    shared = bucket()
    assert shared is not None  # noqa: S101 server mode requires a bucket
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            return PublishResult(None, written=False, uploaded=0)
        workdir = project_dir(project)
        requests = list(
            db.scalars(
                select(StorePublishRequest)
                .where(StorePublishRequest.project_id == project_id)
                .order_by(StorePublishRequest.created_at, StorePublishRequest.id)
            )
        )
        consumed = [r.id for r in requests]
        run_ids = [r.run_id for r in requests if r.run_id is not None]
        run_id = next((r.run_id for r in reversed(requests) if r.run_id), None)
        message_id = next(
            (r.message_id for r in reversed(requests) if r.message_id), None
        )
        if cause is None:
            cause = requests[-1].cause.value if requests else SnapshotCause.WRITE.value

    if workdir.is_dir():
        with workdir_lock(project_id):
            result = _publish(
                project_id,
                shared,
                workdir,
                Producer(
                    cause=cause,
                    run_id=None if run_id is None else str(run_id),
                    message_id=None if message_id is None else str(message_id),
                ),
            )
            if result.version is not None:
                _write_marker(workdir, result.version)
    else:
        result = PublishResult(None, written=False, uploaded=0)

    with new_session() as db:
        db.query(StorePublishRequest).filter(
            StorePublishRequest.id.in_(consumed)
        ).delete(synchronize_session=False)
        if run_ids:
            db.execute(update(Run).where(Run.id.in_(run_ids)).values(published=True))
        db.commit()
    return result


def _publish(
    project_id: uuid.UUID, shared: Bucket, workdir: Path, producer: Producer
) -> PublishResult:
    from pypsa_app.backend.database import new_session  # noqa: PLC0415

    store = HubStore(new_session, shared, project_id)
    tier = Path(tier_root(str(store_dir())))
    try:
        return publish(
            workdir, tier, store, base=store.snapshot(None), producer=producer
        )
    except SnapshotConflict:
        logger.info("Snapshot version taken meanwhile, re-reading it")
        return publish(
            workdir, tier, store, base=store.snapshot(None), producer=producer
        )


_LOCK_NAMESPACE = 0x70797073  # "pyps", the first key of the two-int advisory lock


@contextlib.contextmanager
def workdir_lock(project_id: uuid.UUID) -> Iterator[None]:
    """Serialise the walks and rewrites of one project's workdir across processes."""
    from pypsa_app.backend.database import get_engine  # noqa: PLC0415

    engine = get_engine()
    if engine.dialect.name != "postgresql":
        lock_dir = workdir_locks_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / f"{project_id}.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return
    key = int.from_bytes(project_id.bytes[:4], "big", signed=True)
    params = {"ns": _LOCK_NAMESPACE, "key": key}
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:ns, :key)"), params)
        try:
            yield
        finally:
            # A failed unlock must not hide the body's error, a dead connection drops
            # the lock anyway.
            with contextlib.suppress(Exception):
                conn.rollback()
                conn.execute(text("SELECT pg_advisory_unlock(:ns, :key)"), params)
                conn.commit()


def _marker_version(workdir: Path) -> int | None:
    try:
        version = json.loads(snapshot_marker(workdir).read_text())["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return version if isinstance(version, int) else None


def _write_marker(workdir: Path, version: int) -> None:
    """Record that the workdir holds snapshot `version`, as materialise does."""
    path = snapshot_marker(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": version}))
    tmp.replace(path)


def ensure_current(
    project_id: uuid.UUID,
    *,
    progress: Callable[[int, int], None] | None = None,
    own_run: uuid.UUID | None = None,
) -> Materialised | None:
    """Bring the workdir to the project's current snapshot when it is cold or stale,
    else return None."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415

    shared = bucket()
    if shared is None:
        return None
    with new_session() as db:
        project = db.get(Project, project_id)
        if (
            project is None
            or project.path is not None
            or project.snapshot_version is None
        ):
            return None
        version = project.snapshot_version
        workdir = project_dir(project)
    if _marker_version(workdir) == version:
        return None
    with workdir_lock(project_id):
        done = _materialise_locked(project_id, shared, workdir, progress, own_run)
    if done is None:
        return None
    logger.info(
        "Materialised snapshot %s",
        _marker_version(workdir),
        extra={"project_id": str(project_id), "fetched": done.fetched},
    )
    return done


def _materialise_locked(
    project_id: uuid.UUID,
    shared: Bucket,
    workdir: Path,
    progress: Callable[[int, int], None] | None,
    own_run: uuid.UUID | None,
) -> Materialised | None:
    from pypsa_app.backend.database import new_session  # noqa: PLC0415

    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or project.snapshot_version is None:
            return None
        version = project.snapshot_version
        marker = _marker_version(workdir)
        if marker is not None and marker >= version:
            return None
        live = live_run(db, project)
        if live is not None and live.id != own_run:
            return None
        pending = db.scalar(
            select(StorePublishRequest.id)
            .where(StorePublishRequest.project_id == project_id)
            .limit(1)
        )
    if pending is not None and workdir.is_dir():
        return None
    store = HubStore(new_session, shared, project_id)
    snap = store.snapshot(version)
    if snap is None:
        return None
    return materialise(
        snap, workdir, Path(tier_root(str(store_dir()))), store, progress=progress
    )


def materialise_all() -> int:
    """Bring every provisioned project's workdir current, logging failures, and count
    the rebuilt ones."""
    from pypsa_app.backend.database import new_session  # noqa: PLC0415

    if bucket() is None:
        return 0
    with new_session() as db:
        ids = list(
            db.scalars(
                select(Project.id).where(
                    Project.path.is_(None), Project.snapshot_version.is_not(None)
                )
            )
        )
    rebuilt = 0
    for project_id in ids:
        try:
            rebuilt += ensure_current(project_id) is not None
        except Exception:
            logger.exception(
                "Materialising at boot failed", extra={"project_id": str(project_id)}
            )
    return rebuilt
