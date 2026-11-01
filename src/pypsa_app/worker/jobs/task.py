"""The body of a claimed ``task`` job, running the task and writing its outcome.

Runs in the worker's child process, or in-process under test, with one commit per
transition and the terminal write also closing the job row.
"""

import logging
import uuid
from collections.abc import Callable
from typing import Any, NamedTuple, cast

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import Task, TaskKind, TaskStatus, utcnow
from pypsa_app.backend.schemas.task import TaskResultResponse
from pypsa_app.backend.services.projects.workflow import clone_workflow
from pypsa_app.backend.services.tasks.queue import TERMINAL, settle_failed
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.worker.jobs.attempts import open_attempts

logger = logging.getLogger(__name__)

TaskBody = Callable[[dict[str, Any]], Any]
"""A task body takes the payload and returns the JSON-safe data of the result envelope.

A body raises to fail its task.
"""


def _clone(payload: dict[str, Any]) -> str:
    """Clone a project's workflow into its workdir, returning HEAD's sha."""
    return clone_workflow(
        uuid.UUID(payload["project_id"]), payload["url"], payload["ref"]
    )


TASK_BODIES: dict[TaskKind, TaskBody] = {
    "clone": _clone,
}


_UNSERIALISABLE = "Task result could not be serialised"


class _Work(NamedTuple):
    kind: TaskKind
    payload: dict[str, Any]


def _start(task_id: uuid.UUID) -> tuple[TaskStatus, _Work | None]:
    """Mark the task RUNNING and return its work, or say why it must not run."""
    with new_session() as db:
        task = db.get(Task, task_id)
        if task is None:
            # The project went away with its task rows while the job was open.
            logger.warning("Job names a task that no longer exists")
            jobs.mark_done(db, "task", task_id)
            db.commit()
            return TaskStatus.CANCELLED, None
        if task.status in TERMINAL:
            # A redelivered job for a task already settled.
            jobs.mark_done(db, "task", task_id)
            db.commit()
            return task.status, None
        # Also a re-run of a RUNNING row: bodies are idempotent on their target.
        work = _Work(cast("TaskKind", task.kind), task.payload)
        task.status = TaskStatus.RUNNING
        task.started_at = utcnow()
        db.commit()
        return TaskStatus.RUNNING, work


def _finish(
    task_id: uuid.UUID,
    status: TaskStatus,
    *,
    result: dict[str, Any] | None,
    error: str | None,
) -> TaskStatus:
    with new_session() as db:
        task = db.get(Task, task_id)
        if task is not None and task.status not in TERMINAL:
            task.status = status
            task.result = result
            task.error = error
            task.finished_at = utcnow()
        elif task is not None:
            # Settled while the body ran (cancelled): keep that outcome.
            status = task.status
        jobs.mark_done(db, "task", task_id)
        db.commit()
    return status


def execute_task(task_id: uuid.UUID) -> TaskStatus:
    """Run task ``task_id`` to a terminal status and close its job."""
    status, work = _start(task_id)
    if work is None:
        return status
    try:
        data = TASK_BODIES[work.kind](work.payload)
    except Exception as exc:
        logger.exception(
            "Task %s failed",
            work.kind,
            extra={"error": str(exc), "error_type": type(exc).__name__},
        )
        return _finish(
            task_id, TaskStatus.FAILED, result=None, error=sanitize_task_error(exc)
        )
    try:
        envelope = TaskResultResponse(
            status="success",
            task_id=str(task_id),
            generated_at=utcnow().isoformat(),
            data=data,
            request=work.payload,
        ).model_dump(mode="json")
    except Exception as exc:
        # Pydantic's message names internals, so the user-facing error stays generic.
        logger.exception(
            "Task %s result could not be serialised",
            work.kind,
            extra={"error": str(exc), "error_type": type(exc).__name__},
        )
        return _finish(task_id, TaskStatus.FAILED, result=None, error=_UNSERIALISABLE)
    return _finish(task_id, TaskStatus.SUCCEEDED, result=envelope, error=None)


def entry(task_id: uuid.UUID) -> int:
    """The `task` child: close a settled task, give up past the cap, else run it."""
    with new_session() as db:
        task = db.get(Task, task_id)
        if task is None or task.status in TERMINAL:
            jobs.mark_done(db, "task", task_id)
            db.commit()
            return 0
    attempts = open_attempts("task", task_id)
    if attempts > TASK_ATTEMPTS_CAP:
        logger.warning("Task gave up after %d attempts", attempts)
        with new_session() as db:
            settle_failed(db, task_id, f"gave up after {attempts} attempts")
            db.commit()
        return 0
    execute_task(task_id)
    return 0
