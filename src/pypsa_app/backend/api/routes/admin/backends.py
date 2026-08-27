"""Admin Snakedispatch-backend management + backend-side user assignments."""

import logging
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_backend,
    get_db,
    get_user,
    require_permission,
)
from pypsa_app.backend.models import Permission, SnakedispatchBackend, User
from pypsa_app.backend.schemas.auth import UserResponse
from pypsa_app.backend.schemas.backend import BackendResponse, UserBackendAssign
from pypsa_app.backend.schemas.common import MessageResponse

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/backends", response_model=list[BackendResponse])
def list_backends(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> Sequence[SnakedispatchBackend]:
    """List all registered Snakedispatch backends."""
    return db.scalars(
        select(SnakedispatchBackend).order_by(SnakedispatchBackend.name)
    ).all()


@router.get("/backends/{backend_id}", response_model=BackendResponse)
def get_backend_detail(
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.SYSTEM_MANAGE))
    ],
) -> SnakedispatchBackend:
    """Get a single backend by ID."""
    return backend


@router.get("/backends/{backend_id}/users", response_model=list[UserResponse])
def list_backend_users(
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.SYSTEM_MANAGE))
    ],
) -> list[User]:
    """List users assigned to a backend."""
    return backend.users


@router.post("/backends/{backend_id}/users")
def assign_user_to_backend(
    body: UserBackendAssign,
    db: Annotated[Session, Depends(get_db)],
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.SYSTEM_MANAGE))
    ],
) -> MessageResponse:
    """Assign a user to a backend."""
    user = db.get(User, body.user_id)
    if not user:
        raise HTTPException(404, "User not found")

    if user in backend.users:
        raise HTTPException(409, "User already assigned to this backend")

    backend.users.append(user)
    db.commit()
    logger.info(
        "User %s assigned to backend %s",
        user.username,
        backend.name,
    )
    return MessageResponse(
        message=f"User {user.username} assigned to backend {backend.name}"
    )


@router.delete("/backends/{backend_id}/users/{user_id}")
def unassign_user_from_backend(
    user: Annotated[User, Depends(get_user(Permission.SYSTEM_MANAGE))],
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.SYSTEM_MANAGE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Remove a user from a backend."""
    if user not in backend.users:
        raise HTTPException(404, "User is not assigned to this backend")

    backend.users.remove(user)
    db.commit()
    logger.info(
        "User %s unassigned from backend %s",
        user.username,
        backend.name,
    )
    return MessageResponse(
        message=f"User {user.username} removed from backend {backend.name}"
    )
