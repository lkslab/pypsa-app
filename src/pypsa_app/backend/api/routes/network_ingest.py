"""Network import routes (upload, from-url)."""

from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_owner_project
from pypsa_app.backend.api.utils.streaming import iter_upload_file
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.networks.importer import check_source_suffix
from pypsa_app.backend.services.networks.uploads import (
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


@router.post("/", status_code=202)
async def upload_network(
    file: UploadFile,
    request: Request,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
    project_id: Annotated[UUID | None, Form()] = None,
) -> TaskQueuedResponse:
    """Accept a network file upload and enqueue import as a background task.

    Lands in the caller's personal project unless ``project_id`` names another
    one the caller can edit.
    """
    project = resolve_owner_project(
        db, user, project_id, ProjectRole.EDITOR, request=request
    )
    name = PurePosixPath(file.filename or "").name
    suffix = check_source_suffix(name)
    safe_filename = name[:255]

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    tmp = make_temp_path(user.id, suffix)
    try:
        stream_to_file_with_limit(iter_upload_file(file), tmp, max_bytes)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    try:
        return await queue_task(
            import_network_from_file_flow,
            owner=user,
            db=db,
            label=f"Import {safe_filename}",
            tmp_path=str(tmp),
            original_filename=safe_filename,
            user_id=str(user.id),
            project_id=str(project.id),
        )
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


@router.post("/from-url", status_code=202)
async def create_network_from_url(
    request: Request,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
    url: Annotated[ExternalHttpUrl, Body()],
    project_id: Annotated[UUID | None, Body()] = None,
) -> TaskQueuedResponse:
    """Enqueue a task to download ``url`` and import it as a network.

    Lands in the caller's personal project unless ``project_id`` names another
    one the caller can edit.
    """
    project = resolve_owner_project(
        db, user, project_id, ProjectRole.EDITOR, request=request
    )
    url_str = str(url)
    if url.scheme not in {"http", "https"}:
        raise HTTPException(400, "URL must use http or https")
    check_source_suffix(PurePosixPath(url.path or "").name)

    return await queue_task(
        import_network_from_url_flow,
        owner=user,
        db=db,
        label="Import from URL",
        url=url_str,
        user_id=str(user.id),
        project_id=str(project.id),
    )
