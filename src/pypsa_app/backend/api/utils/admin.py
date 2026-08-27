"""Shared field-diff logic for the admin update handlers."""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Network, Run, User
from pypsa_app.backend.schemas.network import NetworkAdminUpdate
from pypsa_app.backend.schemas.run import RunAdminUpdate


def apply_owner_and_visibility(
    entity: Run | Network,
    body: RunAdminUpdate | NetworkAdminUpdate,
    db: Session,
) -> list[str]:
    """Apply the provided owner and visibility fields, returning change descriptions.

    Raises 400 on an unknown owner or an explicit null owner.
    """
    changes: list[str] = []

    if body.user_id is not None:
        old_owner = entity.owner.username
        new_owner = db.get(User, body.user_id)
        if not new_owner:
            raise HTTPException(400, "Specified owner does not exist")
        entity.user_id = body.user_id
        changes.append(f"owner: {old_owner} -> {new_owner.username}")
        # A project and its contents share one owner, so a handover has to leave
        # the project rather than sit in someone else's.
        if entity.project_id is not None:
            entity.project_id = None
            changes.append("project: detached")
    elif "user_id" in body.model_fields_set:
        raise HTTPException(400, "Cannot set owner to null")

    if body.visibility is not None:
        old_vis = entity.visibility.value
        entity.visibility = body.visibility
        changes.append(f"visibility: {old_vis} -> {body.visibility.value}")

    return changes
