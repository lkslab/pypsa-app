"""Short tasks as rows: queueing, ownership, status mapping, listing, cancel.

A task is a ``tasks`` row plus an open ``jobs`` row inserted in one commit, and
``tasks/task_job.execute_task`` writes the terminal status. The public task id is the
row's UUID.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Task, TaskKind, TaskStatus, utcnow
from pypsa_app.backend.permissions import is_admin
from pypsa_app.backend.schemas.common import ListMeta, MessageResponse
from pypsa_app.backend.schemas.task import (
    TaskListItem,
    TaskListResponse,
    TaskQueuedResponse,
    TaskState,
    TaskStatusResponse,
)
from pypsa_app.backend.services.agent.monitor_subjects import (
    armed_subject_ids,
    clear_subject_monitors,
)
from pypsa_app.backend.settings import API_V1_PREFIX

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)

# The caller's own tasks, capped here.
_LIST_CAP = 200

_LABEL_MAX = 255

_STATE: dict[TaskStatus, TaskState] = {
    TaskStatus.QUEUED: "PENDING",
    TaskStatus.RUNNING: "PROGRESS",
    TaskStatus.SUCCEEDED: "SUCCESS",
    TaskStatus.FAILED: "FAILURE",
    TaskStatus.CANCELLED: "REVOKED",
}

TERMINAL = frozenset({TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED})


def task_state(task: Task) -> TaskState:
    """The public state vocabulary of ``task``'s status."""
    return _STATE[task.status]


def task_status(task: Task) -> TaskStatusResponse:
    """Map one task row onto the public task-status envelope."""
    task_id = str(task.id)
    match task.status:
        case TaskStatus.SUCCEEDED:
            return TaskStatusResponse(
                task_id=task_id, state="SUCCESS", result=task.result
            )
        case TaskStatus.FAILED:
            return TaskStatusResponse(
                task_id=task_id,
                state="FAILURE",
                error=task.error or "Task failed unexpectedly",
            )
        case TaskStatus.CANCELLED:
            return TaskStatusResponse(
                task_id=task_id, state="REVOKED", error="Task was cancelled"
            )
        case TaskStatus.RUNNING:
            return TaskStatusResponse(
                task_id=task_id, state="PROGRESS", message="Processing..."
            )
        case _:
            return TaskStatusResponse(
                task_id=task_id,
                state="PENDING",
                message="Task is waiting to be executed",
            )


def get_task_status(db: Session, task_id: uuid.UUID) -> TaskStatusResponse:
    """The status envelope of ``task_id``."""
    task = db.get(Task, task_id)
    if task is None:
        msg = "Task not found"
        raise NotFoundError(msg)
    return task_status(task)


def require_task_access(db: Session, task_id: uuid.UUID, user: User) -> Task:
    """The task, unless ``user`` did not queue it and is no admin, a 404 either way so
    ids cannot be enumerated.
    """
    task = db.get(Task, task_id)
    if task is None or not (task.user_id == user.id or is_admin(user)):
        msg = "Task not found"
        raise NotFoundError(msg)
    return task


def enqueue_task(  # noqa: PLR0913 one keyword per task column, plus the job's group
    db: Session,
    *,
    kind: TaskKind,
    project: Project,
    payload: dict[str, Any],
    label: str,
    idempotency_key: str | None = None,
    owner: User | None = None,
    group_key: str | None = None,
) -> Task:
    """Insert a QUEUED task and its open job in one commit, a repeated
    ``idempotency_key`` returning the first call's row.
    """
    if idempotency_key is not None:
        existing = _by_key(db, idempotency_key)
        if existing is not None:
            return existing
    task = Task(
        id=uuid.uuid4(),
        kind=kind,
        status=TaskStatus.QUEUED,
        user_id=owner.id if owner is not None else None,
        project_id=project.id,
        label=label[:_LABEL_MAX],
        payload=payload,
        idempotency_key=idempotency_key,
    )
    db.add(task)
    jobs.enqueue(db, "task", task.id, group_key=group_key)
    try:
        db.commit()
    except IntegrityError:
        # A concurrent caller inserted the same key between the read and here.
        db.rollback()
        if idempotency_key is not None:
            existing = _by_key(db, idempotency_key)
            if existing is not None:
                return existing
        raise
    db.refresh(task)
    return task


def _by_key(db: Session, key: str) -> Task | None:
    return db.scalar(select(Task).where(Task.idempotency_key == key))


async def queue_task(
    db: Session,
    *,
    kind: TaskKind,
    owner: User,
    project: Project,
    label: str,
    payload: dict[str, Any],
    group_key: str | None = None,
) -> TaskQueuedResponse:
    """Queue a task for ``owner`` and return the standard queued response, ``label``
    being its name in the owner's listing.
    """
    task = await run_in_threadpool(
        enqueue_task,
        db,
        kind=kind,
        project=project,
        payload=payload,
        label=label,
        owner=owner,
        group_key=group_key,
    )
    logger.debug("Queued task", extra={"task_kind": kind, "task_id": str(task.id)})
    return TaskQueuedResponse(
        task_id=str(task.id),
        status_url=f"{API_V1_PREFIX}/tasks/status/{task.id}",
    )


def list_tasks(db: Session, user: User) -> TaskListResponse:
    """``user``'s own tasks within the job retention window, newest first."""
    cutoff = utcnow() - jobs.JOB_RETENTION
    rows = db.scalars(
        select(Task)
        .where(Task.user_id == user.id, Task.created_at >= cutoff)
        .order_by(Task.created_at.desc())
        .limit(_LIST_CAP)
    ).all()
    monitored = armed_subject_ids(db, user=user, subject_ids=[t.id for t in rows])
    items = [
        TaskListItem(
            task_id=str(task.id),
            label=task.label,
            state=task_state(task),
            created_at=task.created_at,
            monitored=task.id in monitored,
            error=task.error if task.status is TaskStatus.FAILED else None,
        )
        for task in rows
    ]
    return TaskListResponse(
        data=items,
        meta=ListMeta(total=len(items), offset=0, limit=_LIST_CAP, count=len(items)),
    )


def settle_cancelled(db: Session, task_id: uuid.UUID) -> bool:
    """Settle a non-terminal task CANCELLED and close its job, the caller commits.

    Returns False for a task already terminal or gone.
    """
    task = db.get(Task, task_id)
    if task is None or task.status in TERMINAL:
        return False
    task.status = TaskStatus.CANCELLED
    task.finished_at = utcnow()
    jobs.mark_done(db, "task", task_id)
    return True


def settle_failed(db: Session, task_id: uuid.UUID, error: str) -> bool:
    """Settle a non-terminal task FAILED with ``error`` and close its job, the caller
    commits.

    Returns False for a task already terminal or gone.
    """
    task = db.get(Task, task_id)
    if task is None or task.status in TERMINAL:
        return False
    task.status = TaskStatus.FAILED
    task.error = error
    task.finished_at = utcnow()
    jobs.mark_done(db, "task", task_id)
    return True


def cancel_task(db: Session, task_id: uuid.UUID) -> MessageResponse:
    """Cancel a task and drop any armed monitor on it, idempotent.

    A held task is only flagged and its worker settles it.
    """
    target = jobs.request_cancel(db, "task", task_id)
    if target.found and not target.held:
        settle_cancelled(db, task_id)
    clear_subject_monitors(db, task_id)
    db.commit()
    return MessageResponse(message="Task cancellation requested.")


def tasks_by_ids(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Task]:
    """Every task of ``ids`` that still has a row."""
    if not ids:
        return {}
    rows = db.scalars(select(Task).where(Task.id.in_(ids))).all()
    return {task.id: task for task in rows}


def latest_task(db: Session, *, kind: TaskKind, project_id: uuid.UUID) -> Task | None:
    """The project's newest task of ``kind``."""
    return db.scalar(
        select(Task)
        .where(Task.kind == kind, Task.project_id == project_id)
        .order_by(Task.created_at.desc())
        .limit(1)
    )


def upload_tasks(db: Session, project_id: uuid.UUID) -> dict[str, TaskStatus]:
    """The status of each upload task of the project, keyed by its upload id.

    A staged upload converts under an `upload` or `upload_url` task whose payload
    names it; the newest task of an id wins.
    """
    rows = db.scalars(
        select(Task)
        .where(
            Task.project_id == project_id,
            Task.kind.in_(["upload", "upload_url"]),
        )
        .order_by(Task.created_at)
    ).all()
    return {
        str(task.payload["upload_id"]): task.status
        for task in rows
        if isinstance(task.payload, dict) and "upload_id" in task.payload
    }
