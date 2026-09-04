"""Network import routes (upload, from-url)."""

from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, UploadFile
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.network_import import (
    check_source_suffix,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import (
    import_network_from_file_flow,
    import_network_from_url_flow,
    queue_task,
)
from pypsa_app.backend.utils.validation import ExternalHttpUrl

router = APIRouter()


def _iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    while chunk := file.file.read(chunk_size):
        yield chunk


@router.post("/", status_code=202)
async def upload_network(
    file: UploadFile,
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_MODIFY))],
    db: Annotated[Session, Depends(get_db)],
) -> TaskQueuedResponse:
    """Accept a network file upload and enqueue import as a background task."""
    name = PurePosixPath(file.filename or "").name
    try:
        suffix = check_source_suffix(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    safe_filename = name[:255]

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    tmp = make_temp_path(user.id, suffix)
    try:
        stream_to_file_with_limit(_iter_upload_file(file), tmp, max_bytes)
    except ValueError as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(413, str(exc)) from exc
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    try:
        return await queue_task(
            import_network_from_file_flow,
            owner=user,
            db=db,
            tmp_path=str(tmp),
            original_filename=safe_filename,
            user_id=str(user.id),
        )
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


@router.post("/from-url", status_code=202)
async def create_network_from_url(
    url: Annotated[ExternalHttpUrl, Body(embed=True)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_MODIFY))],
    db: Annotated[Session, Depends(get_db)],
) -> TaskQueuedResponse:
    """Enqueue a task to download ``url`` and import it as a network."""
    url_str = str(url)
    if url.scheme not in {"http", "https"}:
        raise HTTPException(400, "URL must use http or https")
    try:
        check_source_suffix(PurePosixPath(url.path or "").name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return await queue_task(
        import_network_from_url_flow,
        owner=user,
        db=db,
        url=url_str,
        user_id=str(user.id),
    )
