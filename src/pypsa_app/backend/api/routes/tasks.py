"""Status and listing endpoints for background tasks"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.api.utils.task import require_task_access
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.task import TaskListResponse, TaskStatusResponse
from pypsa_app.backend.services.runs.tasks import cancel_task as cancel_task_service
from pypsa_app.backend.services.runs.tasks import list_tasks as list_tasks_service
from pypsa_app.backend.tasks import get_task_status_response

router = APIRouter()


@router.get("/")
async def list_tasks(
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskListResponse:
    """List the caller's own background tasks with a live Prefect state.

    Inherently scoped to the caller, no separate access check needed.
    """
    return await list_tasks_service(db, user)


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


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: UUID,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Cancel a background task the caller queued.

    Best-effort and idempotent. A terminal or already-vanished task still
    answers 200, its Prefect flow run is set Cancelling, and any monitor the
    assistant armed on it is cleared so no resume turn fires for it.
    """
    require_task_access(str(task_id), user, db)
    await cancel_task_service(db, str(task_id))
    return MessageResponse(message="Task cancellation requested.")
