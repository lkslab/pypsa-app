"""The shared content store API: pointers, object redirects and uploads."""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi import Path as PathParam
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_run_token
from pypsa_app.backend.schemas.store import (
    Digest,
    PointerResponse,
    PointerWrite,
    PointerWritten,
    UploadComplete,
    UploadMultipart,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services import store
from pypsa_app.backend.services.runs.tokens import RunGrant

router = APIRouter()

Name = Annotated[str, PathParam(max_length=255)]


@router.get("/pointers/{name}")
def get_pointer(name: Name, db: Annotated[Session, Depends(get_db)]) -> PointerResponse:
    """The files a store name points at."""
    return store.lookup_pointer(db, name)


@router.put("/pointers/{name}")
def put_pointer(
    name: Name,
    body: PointerWrite,
    db: Annotated[Session, Depends(get_db)],
    grant: Annotated[RunGrant, Depends(require_run_token)],
) -> PointerWritten:
    """Record a pointer for a run, first writer wins."""
    return store.write_pointer(db, name, body.files, grant.run_id)


@router.get("/objects/{digest}", response_class=RedirectResponse, status_code=307)
def get_object(
    digest: Annotated[Digest, PathParam()], db: Annotated[Session, Depends(get_db)]
) -> RedirectResponse:
    """Redirect to a presigned GET of a published blob."""
    return RedirectResponse(store.object_redirect_url(db, digest), status_code=307)


@router.post("/uploads")
def post_upload(
    body: UploadRequest,
    db: Annotated[Session, Depends(get_db)],
    grant: Annotated[RunGrant, Depends(require_run_token)],  # noqa: ARG001 the gate
) -> UploadPresent | UploadSingle | UploadMultipart:
    """Negotiate how to upload a blob."""
    return store.request_upload(db, body)


@router.post("/uploads/complete")
def post_upload_complete(
    body: UploadComplete,
    db: Annotated[Session, Depends(get_db)],
    grant: Annotated[RunGrant, Depends(require_run_token)],  # noqa: ARG001 the gate
) -> UploadPresent:
    """Finish an upload and verify the stored size."""
    return store.complete_upload(db, body)
