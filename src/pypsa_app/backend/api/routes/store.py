"""The shared content store API: pointers, object redirects and uploads."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParam
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    StoreCaller,
    get_db,
    require_run_token,
    require_run_token_or_session,
    require_store_upload,
)
from pypsa_app.backend.bucket.client import ChunkList
from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.schemas.store import (
    Digest,
    PointerResponse,
    PointerWrite,
    PointerWritten,
    SnapshotPublish,
    SnapshotPublished,
    SnapshotResponse,
    UploadChunked,
    UploadComplete,
    UploadParts,
    UploadPartUrls,
    UploadPresent,
    UploadRequest,
    UploadSingle,
)
from pypsa_app.backend.services import store
from pypsa_app.backend.services.runs.tokens import RunGrant
from pypsa_app.backend.services.store import access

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


@router.get(
    "/objects/{digest}",
    response_class=RedirectResponse,
    status_code=307,
)
def get_object(
    digest: Annotated[Digest, PathParam()], db: Annotated[Session, Depends(get_db)]
) -> Response:
    """Redirect to a presigned GET of a published blob, or stream a chunked one."""
    location = store.object_location(db, digest)
    if isinstance(location, ChunkList):
        return StreamingResponse(
            access.require_bucket().iter_blob(digest),
            media_type="application/octet-stream",
            headers={"Content-Length": str(location.size)},
        )
    return RedirectResponse(location, status_code=307)


@router.post("/uploads")
def post_upload(
    request: Request,
    body: UploadRequest,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],
) -> UploadPresent | UploadSingle | UploadChunked:
    """Negotiate how to upload a blob."""
    require_store_upload(request, db, caller, body.project_id)
    return store.request_upload(db, body)


@router.post("/uploads/parts")
def post_upload_parts(
    request: Request,
    body: UploadParts,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],
) -> UploadPartUrls:
    """Presigned PUTs for the parts of a chunked blob."""
    require_store_upload(request, db, caller, body.project_id)
    return store.request_part_urls(body)


@router.post("/uploads/complete")
def post_upload_complete(
    request: Request,
    body: UploadComplete,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],
) -> UploadPresent:
    """Finish an upload and verify the stored size or parts."""
    require_store_upload(request, db, caller, body.project_id)
    return store.complete_upload(db, body)


PROPOSALS_ONLY_MSG = "a run token publishes only by proposal"


@router.post("/projects/{project_id}/snapshots")
def post_snapshot(
    project_id: UUID,
    body: SnapshotPublish,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],
) -> SnapshotPublished:
    """Publish the next snapshot of a project, or merge a site's proposal."""
    if body.base_version is not None:
        return store.commit_proposal(
            db,
            access.require_bucket(),
            project_id,
            body,
            caller_run_id=caller.run_id,
        )
    if caller.run_id is not None:
        raise ForbiddenError(PROPOSALS_ONLY_MSG)
    return store.publish_snapshot(db, access.require_bucket(), project_id, body)


@router.get("/projects/{project_id}/snapshots/current")
def get_current_snapshot(
    project_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],  # noqa: ARG001 the gate
) -> SnapshotResponse:
    """The project's current snapshot."""
    return store.read_snapshot(db, project_id, None)


@router.get("/projects/{project_id}/snapshots/{version}")
def get_snapshot(
    project_id: UUID,
    version: int,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[StoreCaller, Depends(require_run_token_or_session)],  # noqa: ARG001 the gate
) -> SnapshotResponse:
    """One version of the project's snapshots."""
    return store.read_snapshot(db, project_id, version)
