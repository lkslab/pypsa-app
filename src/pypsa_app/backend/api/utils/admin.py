"""Shared field-diff logic for the admin update handlers.

Bridge: until Task 4 cuts runs over to project roles too, ``Run`` is the only
resource still authorized by ownership + visibility, so it is the only one
this still applies to.
"""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Run, User
from pypsa_app.backend.schemas.run import RunAdminUpdate


def apply_owner_and_visibility(
    entity: Run,
    body: RunAdminUpdate,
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
