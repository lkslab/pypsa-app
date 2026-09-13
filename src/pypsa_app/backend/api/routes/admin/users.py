"""Admin user management routes.

Includes CRUD, activity stats, and user-side mirrors of the user↔backend
many-to-many relationship.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_user,
    require_permission,
)
from pypsa_app.backend.models import (
    Permission,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.auth import (
    PasswordResetRequest,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserRoleUpdate,
    UserStatsResponse,
)
from pypsa_app.backend.schemas.backend import BackendAssign, BackendResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services import users as users_service
from pypsa_app.backend.services.email import send_account_approved_email

router = APIRouter()


@router.get("/users")
def list_users(
    admin: Annotated[User, Depends(require_permission(Permission.USERS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
) -> UserListResponse:
    """List all users"""
    return users_service.list_users_page(db, filters)


@router.get("/users/{user_id}", response_model=UserResponse)
def get_user_detail(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
) -> User:
    """Get a single user by ID."""
    return user


@router.get("/users/{user_id}/stats")
def get_user_stats(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> UserStatsResponse:
    """Aggregated activity stats for a single user."""
    return users_service.user_stats(db, user)


@router.post("/users", response_model=UserResponse, status_code=201)
def create_user(
    body: UserCreate,
    admin: Annotated[User, Depends(require_permission(Permission.USERS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Create an active user with a password. MEMBER or ADMIN, admin's choice."""
    return users_service.create_user(db, body, actor=admin)


@router.patch("/users/{user_id}/role", response_model=UserResponse)
def update_user_role(
    role_update: UserRoleUpdate,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Update user role"""
    return users_service.update_role(db, user, role_update.role, actor=admin)


@router.post("/users/{user_id}/approve", response_model=UserResponse)
def approve_user(
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Approve a pending user"""
    approved = users_service.approve_user(db, user, actor=admin)

    if approved.email:
        background_tasks.add_task(
            send_account_approved_email,
            approved.username,
            approved.email,
        )

    return approved


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_user_password(
    body: PasswordResetRequest,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Set a user's password. No current password needed, this is an admin act."""
    users_service.reset_password(db, user, body.password, actor=admin)
    return Response(status_code=204)


@router.post("/users/{user_id}/disable", response_model=UserResponse)
def disable_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Block a user's login and revoke their sessions. Also serves as reject."""
    return users_service.disable_user(db, user, actor=admin)


@router.post("/users/{user_id}/enable", response_model=UserResponse)
def enable_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Return a disabled user to active."""
    return users_service.enable_user(db, user, actor=admin)


@router.delete("/users/{user_id}")
def delete_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a user"""
    username = users_service.delete_user(db, user, actor=admin)
    return MessageResponse(message=f"User {username} deleted successfully")


# --- User-side many-to-many mirrors ---


@router.get("/users/{user_id}/backends", response_model=list[BackendResponse])
def list_user_backends(
    user: Annotated[User, Depends(get_user(Permission.BACKENDS_MANAGE))],
) -> list[SnakedispatchBackend]:
    """List backends assigned to a user."""
    return user.backends


@router.post("/users/{user_id}/backends")
def assign_backend_to_user(
    body: BackendAssign,
    user: Annotated[User, Depends(get_user(Permission.BACKENDS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Assign a backend to a user (mirror of POST /backends/{id}/users)."""
    backend = users_service.get_backend_or_raise(db, body.backend_id)
    users_service.assign_backend(db, user, backend)
    return MessageResponse(
        message=f"Backend {backend.name} assigned to user {user.username}"
    )


@router.delete("/users/{user_id}/backends/{backend_id}")
def unassign_backend_from_user(
    backend_id: UUID,
    user: Annotated[User, Depends(get_user(Permission.BACKENDS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Remove a backend from a user.

    Mirror of DELETE /backends/{id}/users/{user_id}.
    """
    backend = users_service.get_backend_or_raise(db, backend_id)
    users_service.unassign_backend(db, user, backend)
    return MessageResponse(
        message=f"Backend {backend.name} removed from user {user.username}"
    )
