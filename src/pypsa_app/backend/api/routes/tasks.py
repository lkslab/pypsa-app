"""Status and listing endpoints for background tasks"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.task import TaskListResponse, TaskStatusResponse
from pypsa_app.backend.services.tasks import queue

router = APIRouter()


@router.get("/")
def list_tasks(
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskListResponse:
    """List the caller's own background tasks.

    Inherently scoped to the caller, no separate access check needed.
    """
    return queue.list_tasks(db, user)


@router.get("/status/{task_id}")
def get_task_status(
    task_id: UUID,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskStatusResponse:
    """Get status of a background task the caller queued.

    Someone else's task, or one past its retention, is a 404.

    States:
    - PENDING: Task is waiting to be processed
    - PROGRESS: Task is running (includes progress metadata)
    - SUCCESS: Task completed successfully
    - FAILURE: Task failed with error
    - REVOKED: Task was cancelled
    """
    queue.require_task_access(db, task_id, user)
    return queue.get_task_status(db, task_id)


@router.post("/{task_id}/cancel")
def cancel_task(
    task_id: UUID,
    user: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Cancel a background task the caller queued.

    Idempotent. A terminal or already-pruned task still answers 200, and any
    monitor the assistant armed on it is cleared so no resume turn fires for it.
    """
    queue.require_task_access(db, task_id, user)
    return queue.cancel_task(db, task_id)
