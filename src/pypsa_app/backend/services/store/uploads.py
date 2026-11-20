"""Upload negotiation: presigned single and multipart PUTs into the bucket."""

import math

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.store import (
    UploadComplete,
    UploadMultipart,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services.store import access
from pypsa_app.backend.services.store.pointers import is_published
from pypsa_app.backend.settings import settings

MAX_PARTS = 10000
_PUBLISHED = "a public pointer names this object at another size"


def request_upload(
    db: Session, req: UploadRequest
) -> UploadPresent | UploadSingle | UploadMultipart:
    """How the caller should get this blob into the bucket."""
    bucket = access.require_bucket()
    stored = bucket.head(req.hash)
    if stored == req.size:
        return UploadPresent()
    if stored is not None and is_published(db, req.hash):
        raise UnprocessableError(_PUBLISHED)
    base = settings.store_part_size
    if req.size < base:
        return UploadSingle(url=bucket.presign_put(req.hash))
    part_size = max(base, math.ceil(req.size / MAX_PARTS))
    count = math.ceil(req.size / part_size)
    upload_id = bucket.start_multipart(req.hash)
    urls = [bucket.presign_part(req.hash, upload_id, n) for n in range(1, count + 1)]
    return UploadMultipart(upload_id=upload_id, part_size=part_size, urls=urls)


def complete_upload(db: Session, req: UploadComplete) -> UploadPresent:
    """Assemble a multipart upload and verify the object's size.

    A blob of another size is refused and deleted, unless a public pointer
    names it.
    """
    bucket = access.require_bucket()
    if req.upload_id is not None:
        if is_published(db, req.hash):
            bucket.abort_multipart(req.hash, req.upload_id)
        else:
            parts = sorted((p.number, p.etag) for p in req.parts)
            bucket.complete_multipart(req.hash, req.upload_id, parts)
    if bucket.head(req.hash) != req.size:
        if is_published(db, req.hash):
            raise UnprocessableError(_PUBLISHED)
        bucket.delete(req.hash)
        msg = "the uploaded object does not have the declared size"
        raise UnprocessableError(msg)
    return UploadPresent()
