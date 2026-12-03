"""Admin user management routes."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    admin_user,
    get_active_user,
    get_db,
    require_admin,
)
from pypsa_app.backend.models import (
    User,
)
from pypsa_app.backend.schemas.auth import (
    PasswordResetRequest,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserRoleUpdate,
)
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.wallets import WalletGrant, WalletResponse, WalletUpdate
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.accounts.email import send_account_approved_email
from pypsa_app.backend.services.accounts.users import user_response
from pypsa_app.backend.services.metering import (
    grant_credit,
    patch_wallet,
    wallet_response,
)

router = APIRouter()


@router.get("/users")
def list_users(
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
) -> UserListResponse:
    """List all users"""
    return users_service.list_users_page(db, filters)


@router.get("/users/{user_id}")
def get_user_detail(
    user: Annotated[User, Depends(admin_user)],
) -> UserResponse:
    """Get a single user by ID."""
    return user_response(user)


@router.post("/users", status_code=201)
def create_user(
    body: UserCreate,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Create an active user with a password. MEMBER or ADMIN, admin's choice."""
    return user_response(users_service.create_user(db, body, actor=admin))


@router.patch("/users/{user_id}/role")
def update_user_role(
    role_update: UserRoleUpdate,
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Update user role"""
    return user_response(
        users_service.update_role(db, user, role_update.role, actor=admin)
    )


@router.post("/users/{user_id}/approve")
def approve_user(
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Approve a pending user"""
    approved = users_service.approve_user(db, user, actor=admin)

    if approved.email:
        background_tasks.add_task(
            send_account_approved_email,
            approved.username,
            approved.email,
        )

    return user_response(approved)


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_user_password(
    body: PasswordResetRequest,
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Set a user's password. No current password needed, this is an admin act."""
    users_service.reset_password(db, user, body.password, actor=admin)
    return Response(status_code=204)


@router.post("/users/{user_id}/disable")
def disable_user(
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Block a user's login and revoke their sessions. Also serves as reject."""
    return user_response(users_service.disable_user(db, user, actor=admin))


@router.post("/users/{user_id}/enable")
def enable_user(
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Return a disabled user to active."""
    return user_response(users_service.enable_user(db, user, actor=admin))


@router.delete("/users/{user_id}")
def delete_user(
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a user."""
    return users_service.delete_user(db, user, actor=admin)


@router.get("/users/{user_id}/wallet")
def get_user_wallet(
    user: Annotated[User, Depends(admin_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WalletResponse:
    """A user's wallet, created on first read."""
    return wallet_response(db, user.id)


@router.patch("/users/{user_id}/wallet")
def update_user_wallet(
    body: WalletUpdate,
    user: Annotated[User, Depends(admin_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WalletResponse:
    """Set the monthly credit and hard limit the client sent."""
    return patch_wallet(db, user.id, body.model_dump(exclude_unset=True))


@router.post("/users/{user_id}/wallet/grants")
def grant_user_credit(
    body: WalletGrant,
    user: Annotated[User, Depends(admin_user)],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WalletResponse:
    """Credit the user's wallet."""
    return grant_credit(
        db, user.id, body.amount, actor_id=admin.id, note=body.note or ""
    )
