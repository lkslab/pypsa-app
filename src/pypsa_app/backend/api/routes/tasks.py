"""Generic status endpoint for all background tasks"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.api.utils.task import require_task_access
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.task import TaskStatusResponse
from pypsa_app.backend.tasks import get_task_status_response

router = APIRouter()


@router.get("/status/{task_id}")
async def get_task_status(
    task_id: UUID,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskStatusResponse:
    """Get status of a background task the caller queued.

    Someone else's task, or one whose ownership record has expired, is a 404.

    States:
    - PENDING: Task is waiting to be processed
    - PROGRESS: Task is running (includes progress metadata)
    - SUCCESS: Task completed successfully
    - FAILURE: Task failed with error
    - REVOKED: Task was cancelled
    """
    require_task_access(str(task_id), user, db)
    return await get_task_status_response(str(task_id))
