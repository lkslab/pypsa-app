"""Admin user management routes.

Includes CRUD, activity stats, user-scoped api-keys, and user-side mirrors
of the user↔backend many-to-many relationship.
"""

import logging
from collections.abc import Sequence
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_user,
    require_permission,
)
from pypsa_app.backend.api.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
)
from pypsa_app.backend.models import (
    ApiKey,
    Network,
    Permission,
    Run,
    SnakedispatchBackend,
    User,
    UserRole,
)
from pypsa_app.backend.schemas.api_key import ApiKeyResponse
from pypsa_app.backend.schemas.auth import (
    PasswordResetRequest,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserRoleUpdate,
    UserStatsResponse,
)
from pypsa_app.backend.schemas.backend import BackendAssign, BackendResponse
from pypsa_app.backend.schemas.common import ListMeta, MessageResponse
from pypsa_app.backend.services.email import send_account_approved_email

router = APIRouter()
logger = logging.getLogger(__name__)


_USER_FIELD_MAP: FieldMap = {
    "role": FieldSpec(User.role, enum_coercer(UserRole)),
}


def _is_last_admin(db: Session, user: User) -> bool:
    """Whether demoting or disabling this user would leave no admin at all."""
    if user.role != UserRole.ADMIN:
        return False
    admin_count = db.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
    )
    return admin_count == 1


@router.get("/users")
def list_users(
    admin: Annotated[User, Depends(require_permission(Permission.USERS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
    filters: Annotated[FilteredListParams, Depends()],
    db: Annotated[Session, Depends(get_db)],
) -> UserListResponse:
    """List all users"""
    query = select(User)

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _USER_FIELD_MAP,
        text_fields=(User.username, User.email),
    )

    users_query, total = apply_pagination(
        query,
        User,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "username", "email", "last_login", "role"},
    )
    users = db.scalars(users_query).all()

    return UserListResponse(
        data=[UserResponse.model_validate(u) for u in users],
        meta=ListMeta.model_validate(list_meta(total, filters, len(users))),
    )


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
    user_id = user.id

    net_row = db.execute(
        select(
            func.count(Network.id),
            func.coalesce(func.sum(Network.record_size), 0),
            func.max(Network.created_at),
        ).where(Network.user_id == user_id)
    ).one()
    networks_count, total_storage_bytes, max_network_created = net_row

    run_rows = db.execute(
        select(Run.status, func.count())
        .where(Run.user_id == user_id)
        .group_by(Run.status)
    ).all()
    runs_by_status = {str(status): count for status, count in run_rows}
    runs_total = sum(runs_by_status.values())

    backend_rows = (
        db.execute(
            select(SnakedispatchBackend.name, func.count())
            .join(Run, Run.backend_id == SnakedispatchBackend.id)
            .where(Run.user_id == user_id)
            .group_by(SnakedispatchBackend.name)
        )
        .tuples()
        .all()
    )
    runs_by_backend = dict(backend_rows)

    max_run_created = db.scalar(
        select(func.max(Run.created_at)).where(Run.user_id == user_id)
    )

    max_api_key_used = db.scalar(
        select(func.max(ApiKey.last_used_at)).where(ApiKey.user_id == user_id)
    )

    candidates = [
        user.last_login,
        max_network_created,
        max_run_created,
        max_api_key_used,
    ]
    last_activity = max((c for c in candidates if c is not None), default=None)

    return UserStatsResponse(
        networks_count=networks_count,
        runs_total=runs_total,
        runs_by_status=runs_by_status,
        runs_by_backend=runs_by_backend,
        total_storage_bytes=int(total_storage_bytes),
        last_activity=last_activity,
    )


@router.post("/users", response_model=UserResponse, status_code=201)
def create_user(
    body: UserCreate,
    admin: Annotated[User, Depends(require_permission(Permission.USERS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Create an active user with a password. USER or ADMIN only."""
    if body.role == UserRole.BOT:
        raise HTTPException(
            400, "Use POST /admin/service-accounts to create service accounts"
        )
    if body.role not in (UserRole.USER, UserRole.ADMIN):
        raise HTTPException(400, f"Cannot create a user with role '{body.role.value}'")

    if db.scalar(select(User.id).where(User.username == body.username)) is not None:
        raise HTTPException(409, "Username already taken")
    if body.email is not None and (
        db.scalar(select(User.id).where(User.email == body.email)) is not None
    ):
        raise HTTPException(409, "Email already taken")

    user = User(
        username=body.username,
        email=body.email,
        role=body.role,
        avatar_url=body.avatar_url,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(409, "Username or email already taken") from e
    db.refresh(user)

    logger.info(
        "User created: %s (role=%s) by %s",
        user.username,
        body.role,
        admin.username,
    )
    return user


@router.patch("/users/{user_id}/role", response_model=UserResponse)
def update_user_role(
    role_update: UserRoleUpdate,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Update user role"""
    if role_update.role != UserRole.ADMIN and _is_last_admin(db, user):
        raise HTTPException(409, "Cannot demote the last admin")
    if user.id == admin.id and role_update.role != UserRole.ADMIN:
        raise HTTPException(400, "Cannot remove your own admin role")

    old_role = user.role
    user.role = role_update.role
    db.commit()
    db.refresh(user)

    logger.info(
        "User role updated: %s (%s -> %s) by %s",
        user.username,
        old_role,
        user.role,
        admin.username,
    )

    return user


@router.post("/users/{user_id}/approve", response_model=UserResponse)
def approve_user(
    background_tasks: BackgroundTasks,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Approve a pending user"""
    if user.role != UserRole.PENDING:
        raise HTTPException(
            400,
            f"User is not pending approval (current role: {user.role.value})",
        )

    user.role = UserRole.USER
    db.commit()
    db.refresh(user)

    logger.info("User approved: %s by %s", user.username, admin.username)

    if user.email:
        background_tasks.add_task(
            send_account_approved_email,
            user.username,
            user.email,
        )

    return user


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_user_password(
    body: PasswordResetRequest,
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Set a user's password. No current password needed, this is an admin act."""
    user.password_hash = hash_password(body.password)
    db.commit()

    # Revoke all of the target's sessions so the old password's holder is out.
    # A store outage must not undo the committed reset.
    try:
        session_module.get_session_store().delete_user_sessions(user.id)
    except session_module.STORE_TRANSIENT_ERRORS:
        logger.exception("Could not revoke sessions after password reset")

    logger.info("Password reset for %s by %s", user.username, admin.username)
    return Response(status_code=204)


@router.post("/users/{user_id}/deactivate", status_code=204)
def deactivate_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Block a user's login by moving them to pending. Also serves as reject."""
    if _is_last_admin(db, user):
        raise HTTPException(409, "Cannot deactivate the last admin")

    user.role = UserRole.PENDING
    db.commit()

    logger.info("User deactivated: %s by %s", user.username, admin.username)
    return Response(status_code=204)


@router.delete("/users/{user_id}")
def delete_user(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a user"""
    if user.id == admin.id:
        raise HTTPException(400, "Cannot delete yourself")

    username = user.username
    db.delete(user)
    db.commit()

    logger.info("User deleted: %s by %s", username, admin.username)

    return MessageResponse(message=f"User {username} deleted successfully")


# --- User-side many-to-many mirrors and user-scoped api-keys ---


@router.get("/users/{user_id}/backends", response_model=list[BackendResponse])
def list_user_backends(
    user: Annotated[User, Depends(get_user(Permission.SYSTEM_MANAGE))],
) -> list[SnakedispatchBackend]:
    """List backends assigned to a user."""
    return user.backends


@router.post("/users/{user_id}/backends")
def assign_backend_to_user(
    body: BackendAssign,
    user: Annotated[User, Depends(get_user(Permission.SYSTEM_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Assign a backend to a user (mirror of POST /backends/{id}/users)."""
    backend = db.get(SnakedispatchBackend, body.backend_id)
    if not backend:
        raise HTTPException(404, "Backend not found")

    if backend in user.backends:
        raise HTTPException(409, "Backend already assigned to this user")

    user.backends.append(backend)
    db.commit()
    logger.info("Backend %s assigned to user %s", backend.name, user.username)
    return MessageResponse(
        message=f"Backend {backend.name} assigned to user {user.username}"
    )


@router.delete("/users/{user_id}/backends/{backend_id}")
def unassign_backend_from_user(
    backend_id: UUID,
    user: Annotated[User, Depends(get_user(Permission.SYSTEM_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Remove a backend from a user.

    Mirror of DELETE /backends/{id}/users/{user_id}.
    """
    backend = db.get(SnakedispatchBackend, backend_id)
    if not backend:
        raise HTTPException(404, "Backend not found")

    if backend not in user.backends:
        raise HTTPException(404, "Backend is not assigned to this user")

    user.backends.remove(backend)
    db.commit()
    logger.info("Backend %s unassigned from user %s", backend.name, user.username)
    return MessageResponse(
        message=f"Backend {backend.name} removed from user {user.username}"
    )


@router.get("/users/{user_id}/api-keys", response_model=list[ApiKeyResponse])
def list_user_api_keys(
    user: Annotated[User, Depends(get_user(Permission.USERS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> Sequence[ApiKey]:
    """List API keys owned by a user.

    users:manage, like everything else about a user. The backend-assignment
    routes below are system:manage instead, because a backend is infrastructure
    and both directions of that relationship agree on it.
    """
    return db.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == user.id)
        .order_by(ApiKey.created_at.desc())
    ).all()
