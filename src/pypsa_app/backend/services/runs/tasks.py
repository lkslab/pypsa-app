"""The caller's owned background tasks, listed with a live Prefect state.

One DB read for the owner rows, one batched Prefect read for their flow
runs (``read_flow_runs_by_ids``), and one query for which of the surviving
rows an armed monitor already watches. Every row's state comes from
``tasks.dispatch.task_state_from_flow_run``, the one vocabulary used here.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import TaskOwner, utcnow
from pypsa_app.backend.schemas.common import ListMeta, MessageResponse
from pypsa_app.backend.schemas.task import TaskListItem, TaskListResponse, TaskState
from pypsa_app.backend.services.agent.monitor_subjects import (
    armed_subject_ids,
    clear_subject_monitors,
)
from pypsa_app.backend.services.runs.control import cancel_prefect_run
from pypsa_app.backend.tasks.dispatch import (
    OWNERSHIP_RETENTION,
    read_flow_runs_by_ids,
    task_state_from_flow_run,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User

# The caller's own tasks, capped here.
_LIST_CAP = 200

# Prefect may not have materialized a just-submitted flow run yet, so a
# missing one this fresh still reads PENDING rather than dropping.
_MISSING_FLOW_RUN_GRACE = timedelta(minutes=5)


async def list_tasks(db: Session, user: User) -> TaskListResponse:
    """``user``'s own tasks within the ownership retention window, newest first.

    A row whose flow run Prefect no longer reports reads PENDING while still
    fresh (not yet materialized) and is dropped once old enough that it must
    have been vacuumed instead of merely delayed.
    """
    cutoff = utcnow() - OWNERSHIP_RETENTION
    owners = db.scalars(
        select(TaskOwner)
        .where(TaskOwner.user_id == user.id, TaskOwner.created_at >= cutoff)
        .order_by(TaskOwner.created_at.desc())
        .limit(_LIST_CAP)
    ).all()

    ids = [uuid.UUID(owner.task_id) for owner in owners]
    flow_runs = await read_flow_runs_by_ids(ids)

    now = utcnow()
    surviving: list[tuple[TaskOwner, TaskState, str | None]] = []
    for owner, task_uuid in zip(owners, ids, strict=True):
        flow_run = flow_runs.get(task_uuid)
        if flow_run is None:
            if now - owner.created_at < _MISSING_FLOW_RUN_GRACE:
                surviving.append((owner, "PENDING", None))
            continue
        state = task_state_from_flow_run(flow_run)
        error = None
        if state == "FAILURE" and flow_run.state is not None:
            error = flow_run.state.message
        surviving.append((owner, state, error))

    monitored = armed_subject_ids(
        db,
        user=user,
        subject_ids=[uuid.UUID(owner.task_id) for owner, _, _ in surviving],
    )
    items = [
        TaskListItem(
            task_id=owner.task_id,
            label=owner.label,
            state=state,
            created_at=owner.created_at,
            monitored=uuid.UUID(owner.task_id) in monitored,
            error=error,
        )
        for owner, state, error in surviving
    ]

    return TaskListResponse(
        data=items,
        meta=ListMeta(total=len(items), offset=0, limit=_LIST_CAP, count=len(items)),
    )


async def cancel_task(db: Session, task_id: str) -> MessageResponse:
    """Cancel a task's flow run and drop any armed monitor on it.

    Best-effort and idempotent. A terminal or vanished task still returns
    normally, since ``cancel_prefect_run`` already suppresses a vanished run.
    """
    await cancel_prefect_run(uuid.UUID(task_id))
    clear_subject_monitors(db, uuid.UUID(task_id))
    db.commit()
    return MessageResponse(message="Task cancellation requested.")


__all__ = ["cancel_task", "list_tasks"]
