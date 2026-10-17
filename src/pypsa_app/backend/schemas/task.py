"""Task response schemas"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from pypsa_app.backend.schemas.common import ListMeta

# The public states every Prefect state type collapses onto, shared by the
# status poll and the task listing so both read the one vocabulary.
TaskState = Literal["PENDING", "PROGRESS", "SUCCESS", "FAILURE", "REVOKED"]


class TaskQueuedResponse(BaseModel):
    """Response when a task is queued"""

    task_id: str
    status_url: str
    message: str = "Task queued. Poll status_url for results."


class TaskStatusResponse(BaseModel):
    """Response when polling task status"""

    task_id: str
    state: TaskState
    message: str | None = None
    current: int | None = None
    total: int | None = None
    result: Any | None = None
    error: str | None = None


class TaskListItem(BaseModel):
    """One owned task row in the listing, with its live Prefect-mapped state."""

    task_id: str
    label: str
    state: TaskState
    created_at: datetime
    monitored: bool
    error: str | None = None


class TaskListResponse(BaseModel):
    """The caller's owned background tasks."""

    data: list[TaskListItem]
    meta: ListMeta


class TaskResultResponse(BaseModel):
    """Unified result model for completed tasks"""

    status: Literal["success", "error"]
    task_id: str
    generated_at: str | None = None
    data: Any | None = None
    request: dict[str, Any] | None = None
    error: str | None = None
