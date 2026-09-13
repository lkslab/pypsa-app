"""Task access control for the API layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import select

from pypsa_app.backend.models import TaskOwner, User
from pypsa_app.backend.permissions import is_admin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def require_task_access(task_id: str, user: User, db: Session) -> None:
    """Raise 404 unless ``user`` queued the task or is an admin.

    404 rather than 403 throughout, so polling cannot enumerate task ids.
    """
    owner_id = db.scalar(select(TaskOwner.user_id).where(TaskOwner.task_id == task_id))
    if owner_id == user.id:
        return
    if owner_id is not None and is_admin(user):
        return
    raise HTTPException(404, "Task not found")
