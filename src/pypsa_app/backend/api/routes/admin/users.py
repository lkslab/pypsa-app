"""Admin user management routes."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_backend_registry,
    get_db,
    get_report_run_registry,
    get_user,
    require_permission,
)
from pypsa_app.backend.models import (
    Permission,
    User,
)
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.auth import (
    PasswordResetRequest,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserRoleUpdate,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services import users as users_service
from pypsa_app.backend.services.email import send_account_approved_email
from pypsa_app.backend.services.report_runs import ReportRunRegistry
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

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
async def delete_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
    report_run_registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> MessageResponse:
    """Delete a user, taking their personal project along with it."""
    username = await users_service.delete_user(
        db,
        user,
        actor=admin,
        registry=registry,
        report_run_registry=report_run_registry,
    )
    return MessageResponse(message=f"User {username} deleted successfully")
