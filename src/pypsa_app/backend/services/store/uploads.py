"""Upload negotiation: presigned PUTs bound to the claimed sha256.

A blob up to the part size is one object. A larger one is uploaded as parts
of exactly the part size (the last may be shorter), then named by a chunk list
once the joined parts hash to the blob's sha256.
"""

import hashlib

from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket, ChunkList, Part
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.store import (
    UploadChunked,
    UploadComplete,
    UploadParts,
    UploadPartUrls,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services.store import access
from pypsa_app.backend.services.store.pointers import is_published
from pypsa_app.backend.settings import settings

_PUBLISHED = "a public pointer names this object at another size"


def _part_count(size: int, part_size: int) -> int:
    return -(-size // part_size)


def _joined_digest(bucket: Bucket, parts: list[Part]) -> str:
    sha = hashlib.sha256()
    for part in parts:
        try:
            for chunk in bucket.iter_blob(part.hash):
                sha.update(chunk)
        except FileNotFoundError as exc:
            msg = "a part left the bucket during completion"
            raise UnprocessableError(msg) from exc
    return sha.hexdigest()


def _check_part_layout(size: int, hashes: list[str]) -> None:
    part_size = settings.store_part_size
    if size <= part_size:
        msg = "a blob of at most one part is uploaded as a single object"
        raise UnprocessableError(msg)
    if len(hashes) != _part_count(size, part_size):
        msg = "the part count does not match the size and the part size"
        raise UnprocessableError(msg)


def request_upload(
    db: Session, req: UploadRequest
) -> UploadPresent | UploadSingle | UploadChunked:
    """How the caller should get this blob into the bucket."""
    bucket = access.require_bucket()
    stored = bucket.head_blob(req.hash)
    if stored == req.size:
        return UploadPresent()
    if stored is not None and is_published(db, req.hash):
        raise UnprocessableError(_PUBLISHED)
    part_size = settings.store_part_size
    if req.size > part_size:
        return UploadChunked(part_size=part_size)
    return UploadSingle(url=bucket.presign_put(req.hash))


def request_part_urls(req: UploadParts) -> UploadPartUrls:
    """A presigned PUT for each part the bucket does not hold yet."""
    bucket = access.require_bucket()
    _check_part_layout(req.size, req.parts)
    return UploadPartUrls(
        urls=[
            None if bucket.head(h) is not None else bucket.presign_put(h)
            for h in req.parts
        ]
    )


def complete_upload(db: Session, req: UploadComplete) -> UploadPresent:
    """Verify the uploaded object's size, or the parts of a chunked blob."""
    if req.parts is not None:
        return _complete_chunked(db, req.hash, req.size, req.parts)
    bucket = access.require_bucket()
    if bucket.head_blob(req.hash) != req.size:
        if is_published(db, req.hash):
            raise UnprocessableError(_PUBLISHED)
        bucket.delete(req.hash)
        msg = "the uploaded object does not have the declared size"
        raise UnprocessableError(msg)
    return UploadPresent()


def _complete_chunked(
    db: Session, digest: str, size: int, hashes: list[str]
) -> UploadPresent:
    bucket = access.require_bucket()
    part_size = settings.store_part_size
    _check_part_layout(size, hashes)
    parts: list[Part] = []
    for i, h in enumerate(hashes):
        stored = bucket.head(h)
        last = i == len(hashes) - 1
        if stored is None:
            msg = f"part {i} is not in the bucket"
            raise UnprocessableError(msg)
        if stored != part_size and not last:
            msg = f"part {i} is not a full part"
            raise UnprocessableError(msg)
        parts.append(Part(h, stored))
    if sum(p.size for p in parts) != size:
        msg = "the parts do not add up to the declared size"
        raise UnprocessableError(msg)
    existing = bucket.head_blob(digest)
    if existing == size:
        return UploadPresent()
    if existing is not None and is_published(db, digest):
        raise UnprocessableError(_PUBLISHED)
    if _joined_digest(bucket, parts) != digest:
        msg = "the parts do not hash to the declared sha256"
        raise UnprocessableError(msg)
    bucket.write_chunk_list(digest, ChunkList(size, part_size, tuple(parts)))
    return UploadPresent()
