"""Upload negotiation: presigned PUTs bound to the claimed sha256."""

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.store import (
    UploadComplete,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services.store import access
from pypsa_app.backend.services.store.pointers import is_published
from pypsa_app.backend.settings import settings

_PUBLISHED = "a public pointer names this object at another size"


def request_upload(db: Session, req: UploadRequest) -> UploadPresent | UploadSingle:
    """How the caller should get this blob into the bucket."""
    bucket = access.require_bucket()
    stored = bucket.head(req.hash)
    if stored == req.size:
        return UploadPresent()
    if stored is not None and is_published(db, req.hash):
        raise UnprocessableError(_PUBLISHED)
    if req.size > settings.store_max_blob_size:
        msg = "the blob is larger than the shared store accepts"
        raise UnprocessableError(msg)
    return UploadSingle(url=bucket.presign_put(req.hash))


def complete_upload(db: Session, req: UploadComplete) -> UploadPresent:
    """Verify the uploaded object's size.

    A blob of another size is refused and deleted, unless a public pointer
    names it.
    """
    bucket = access.require_bucket()
    if bucket.head(req.hash) != req.size:
        if is_published(db, req.hash):
            raise UnprocessableError(_PUBLISHED)
        bucket.delete(req.hash)
        msg = "the uploaded object does not have the declared size"
        raise UnprocessableError(msg)
    return UploadPresent()
