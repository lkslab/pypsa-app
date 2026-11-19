"""Store pointers: the name to blob mapping behind the plugin's lookups."""

import uuid
from posixpath import normpath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import StoreName, StorePointer, StoreTier
from pypsa_app.backend.schemas.store import PointerResponse, PointerWritten, StoreFile
from pypsa_app.backend.services.store import access

MAX_NAME = 255


def _check_name(name: str) -> None:
    if not name or len(name) > MAX_NAME or "/" in name or name in {".", ".."}:
        msg = "invalid pointer name"
        raise UnprocessableError(msg)


def _check_files(name: str, files: list[StoreFile]) -> None:
    paths = [f.path for f in files]
    if len(set(paths)) != len(paths):
        msg = "duplicate paths"
        raise UnprocessableError(msg)
    if "" in paths:
        if len(files) != 1:
            msg = "a file pointer names exactly one file"
            raise UnprocessableError(msg)
        return
    for path in paths:
        if (
            path.startswith("/")
            or "\\" in path
            or normpath(path) != path
            or {".", ".."} & set(path.split("/"))
            or len(name) + 1 + len(path) > 512  # noqa: PLR2004 the key column
        ):
            msg = f"invalid tree path {path!r}"
            raise UnprocessableError(msg)


def _rows(db: Session, name: str) -> list[StorePointer]:
    stmt = select(StorePointer).where(
        StorePointer.tier == StoreTier.PUBLIC,
        (StorePointer.key == name)
        | StorePointer.key.startswith(f"{name}/", autoescape=True),
    )
    return list(db.scalars(stmt))


def _files(name: str, rows: list[StorePointer]) -> list[StoreFile]:
    return [
        StoreFile(
            path=r.key.removeprefix(f"{name}/") if r.key != name else "",
            hash=r.hash,
            size=r.size,
        )
        for r in rows
    ]


def _as_set(files: list[StoreFile]) -> set[tuple[str, str, int]]:
    return {(f.path, f.hash, f.size) for f in files}


def lookup_pointer(db: Session, name: str) -> PointerResponse:
    """The files a name points at, 404 when it has no pointer."""
    _check_name(name)
    rows = _rows(db, name)
    if not rows:
        msg = "no such pointer"
        raise NotFoundError(msg)
    created = min(r.created_at for r in rows)
    return PointerResponse(files=_files(name, rows), created_at=created)


def write_pointer(
    db: Session, name: str, files: list[StoreFile], run_id: uuid.UUID
) -> PointerWritten:
    """Record a pointer, first writer wins.

    Reports ``written=False`` for an identical rewrite. Raises on a conflicting
    one, or when the bucket lacks a named blob or holds it at another size.
    """
    _check_name(name)
    _check_files(name, files)
    bucket = access.require_bucket()
    for f in files:
        if bucket.head(f.hash) != f.size:
            msg = f"the bucket does not hold {f.hash} at {f.size} bytes"
            raise UnprocessableError(msg)

    existing = _rows(db, name)
    if existing:
        return PointerWritten(written=_same_or_conflict(name, existing, files))
    db.add(StoreName(tier=StoreTier.PUBLIC, name=name))
    db.add_all(
        StorePointer(
            tier=StoreTier.PUBLIC,
            key=name if f.path == "" else f"{name}/{f.path}",
            hash=f.hash,
            size=f.size,
            producer_run_id=run_id,
        )
        for f in files
    )
    try:
        db.commit()
    except IntegrityError:
        # A concurrent writer took the name.
        db.rollback()
        return PointerWritten(written=_same_or_conflict(name, _rows(db, name), files))
    return PointerWritten(written=True)


def _same_or_conflict(
    name: str, existing: list[StorePointer], files: list[StoreFile]
) -> bool:
    if _as_set(_files(name, existing)) != _as_set(files):
        msg = "the name already points at other files"
        raise ConflictError(msg)
    return False


def is_published(db: Session, digest: str) -> bool:
    """Whether a public pointer names this blob."""
    return (
        db.scalar(
            select(StorePointer.id)
            .where(StorePointer.tier == StoreTier.PUBLIC, StorePointer.hash == digest)
            .limit(1)
        )
        is not None
    )


def object_redirect_url(db: Session, digest: str) -> str:
    """A presigned GET for a blob a public pointer names, 404 otherwise."""
    named = is_published(db, digest)
    bucket = access.require_bucket()
    if not named or bucket.head(digest) is None:
        msg = "no such object"
        raise NotFoundError(msg)
    return bucket.presign_get(digest)
