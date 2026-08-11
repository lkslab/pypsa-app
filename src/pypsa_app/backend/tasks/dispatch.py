"""Shared utilities for task status responses"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.orm import Session

from pypsa_app.backend.models import TaskOwner, User
from pypsa_app.backend.schemas.task import TaskQueuedResponse, TaskStatusResponse
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.tasks.queue import TaskLike, get_result
from pypsa_app.backend.utils.errors import sanitize_task_error

logger = logging.getLogger(__name__)

# Matches the Celery result_expires: past it the task_id resolves to nothing,
# so the ownership row has nothing left to protect.
OWNERSHIP_RETENTION = timedelta(seconds=86400)


def get_task_status_response(task_id: str) -> TaskStatusResponse:
    """Get standardized task status response"""
    task = get_result(task_id)
    response = {"task_id": task_id, "state": task.state}

    match task.state:
        case "PENDING":
            response["message"] = "Task is waiting to be executed"
        case "PROGRESS":
            info = task.info or {}
            response["message"] = info.get("status", "Processing...")
            if current := info.get("current"):
                response["current"] = current
            if total := info.get("total"):
                response["total"] = total
        case "SUCCESS":
            response["result"] = task.result
        case "FAILURE":
            # Celery surfaces the exception object, the in-memory queue the
            # exception text. Sanitize both into the same envelope.
            info = task.info
            if isinstance(info, Exception):
                response["error"] = sanitize_task_error(info)
            else:
                response["error"] = str(info) if info else "Task failed unexpectedly"
        case "STARTED":
            response["message"] = "Task has started"
        case "RETRY":
            response["message"] = "Task is being retried"
        case "REVOKED":
            response["error"] = "Task was cancelled"
        case _:
            # A state the schema does not list would fail response validation,
            # so report it as pending: the client polls on, which is right for
            # anything that is neither a success nor a failure.
            logger.warning("Unknown task state %r for %s", task.state, task_id)
            response["state"] = "PENDING"
            response["message"] = "Task in unknown state"

    return TaskStatusResponse(**response)


def _record_owner(db: Session, task_id: str, user_id: UUID) -> None:
    """Persist who may read this task's result, and drop rows past the TTL.

    Committed before the caller gets the id back, since the client may poll the
    moment it does.
    """
    db.add(TaskOwner(task_id=task_id, user_id=user_id))
    # Naive UTC: the column is TIMESTAMP WITHOUT TIME ZONE, as every other
    # created_at here is, so an aware bound would be compared in server time.
    cutoff = datetime.now(UTC).replace(tzinfo=None) - OWNERSHIP_RETENTION
    db.execute(delete(TaskOwner).where(TaskOwner.created_at < cutoff))
    db.commit()


def queue_task(
    celery_task: TaskLike, *, owner: User, db: Session, **kwargs: object
) -> TaskQueuedResponse:
    """Queue Celery task for ``owner`` and return standard response."""
    task = celery_task.apply_async(kwargs=kwargs)
    _record_owner(db, task.id, owner.id)
    logger.debug(
        "Queued Celery task",
        extra={
            "task_name": celery_task.name,
            "task_id": task.id,
        },
    )

    return TaskQueuedResponse(
        task_id=task.id,
        status_url=f"{API_V1_PREFIX}/tasks/status/{task.id}",
    )
