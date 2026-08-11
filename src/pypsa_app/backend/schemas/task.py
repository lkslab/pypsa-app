"""Task response schemas"""

from typing import Any, Literal, TypedDict

from pydantic import BaseModel


class TaskQueuedResponse(BaseModel):
    """Response when a task is queued"""

    task_id: str
    status_url: str
    message: str = "Task queued. Poll status_url for results."


class TaskStatusResponse(BaseModel):
    """Response when polling task status"""

    task_id: str
    # Celery's own states plus the PROGRESS one the tasks set themselves. The
    # handler used to answer four of these and a catch-all message, which the
    # narrower Literal then rejected — a 500 exactly when a task was retrying.
    state: Literal[
        "PENDING", "STARTED", "PROGRESS", "RETRY", "SUCCESS", "FAILURE", "REVOKED"
    ]
    message: str | None = None
    current: int | None = None
    total: int | None = None
    result: Any | None = None
    error: str | None = None


class TaskResultResponse(BaseModel):
    """Unified result model for completed tasks"""

    status: Literal["success", "error"]
    task_id: str
    generated_at: str | None = None
    data: Any | None = None
    request: dict[str, Any] | None = None
    error: str | None = None


class TaskResult(TypedDict):
    """
    TaskResultResponse after model_dump — the shape Celery stores and the client
    polls back. Celery results have to be plain JSON, so the boundary is a dict;
    naming it keeps callers from having to read the task body to learn the keys.
    A `status` of "error" means the task completed but the work inside failed.
    """

    status: Literal["success", "error"]
    task_id: str
    generated_at: str | None
    data: Any | None
    request: dict[str, Any] | None
    error: str | None
