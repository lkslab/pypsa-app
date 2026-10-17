"""Users service: admin list/stats/create/role/approve/reset/disable/enable/delete."""

import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.audit import audit_backend_event
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
)
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Permission,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.permissions import (
    get_role_permissions,
    permission_names_for_role,
)
from pypsa_app.backend.schemas.auth import (
    PermissionsResponse,
    UserCreate,
    UserListResponse,
    UserResponse,
)
from pypsa_app.backend.schemas.backend import BackendResponse
from pypsa_app.backend.schemas.common import (
    FilteredListParams,
    ListMeta,
    MessageResponse,
)
from pypsa_app.backend.services.runs.access import backend_response

logger = logging.getLogger(__name__)

_USER_FIELD_MAP: FieldMap = {
    "role": FieldSpec(User.role, enum_coercer(UserRole)),
    "status": FieldSpec(User.status, enum_coercer(UserStatus)),
}


class UserAdminError(DomainError):
    """A user admin action was refused. Status is per refusal."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def _is_last_admin(db: Session, user: User) -> bool:
    """Whether demoting or disabling this user would leave no admin at all."""
    if user.role != UserRole.ADMIN:
        return False
    admin_count = db.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
    )
    return admin_count == 1


def user_response(user: User) -> UserResponse:
    """A user row as the API reports it, with the permissions its role grants."""
    response = UserResponse.model_validate(user)
    response.permissions = permission_names_for_role(user.role)
    return response


def list_users_page(db: Session, filters: FilteredListParams) -> UserListResponse:
    """List users with pagination, an optional role filter, and text search."""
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
        data=[user_response(u) for u in users],
        meta=ListMeta.model_validate(list_meta(total, filters, len(users))),
    )


def create_user(db: Session, body: UserCreate, *, actor: User) -> User:
    """Create an active user with a password."""
    if db.scalar(select(User.id).where(User.username == body.username)) is not None:
        raise UserAdminError(409, "Username already taken")
    if body.email is not None and (
        db.scalar(select(User.id).where(User.email == body.email)) is not None
    ):
        raise UserAdminError(409, "Email already taken")

    user = User(
        username=body.username,
        email=body.email,
        role=body.role,
        status=UserStatus.ACTIVE,
        avatar_url=body.avatar_url,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise UserAdminError(409, "Username or email already taken") from e
    db.refresh(user)

    logger.info(
        "User created: %s (role=%s) by %s",
        user.username,
        body.role,
        actor.username,
    )
    return user


def update_role(db: Session, user: User, role: UserRole, *, actor: User) -> User:
    """Change a user's role, guarding against orphaning admin access."""
    if role != UserRole.ADMIN and _is_last_admin(db, user):
        raise UserAdminError(409, "Cannot demote the last admin")
    if user.id == actor.id and role != UserRole.ADMIN:
        raise UserAdminError(400, "Cannot remove your own admin role")

    old_role = user.role
    user.role = role
    db.commit()
    db.refresh(user)

    logger.info(
        "User role updated: %s (%s -> %s) by %s",
        user.username,
        old_role,
        user.role,
        actor.username,
    )

    return user


def approve_user(db: Session, user: User, *, actor: User) -> User:
    """Approve a pending user, moving it to active. Role is untouched."""
    if user.status != UserStatus.PENDING:
        msg = f"User is not pending approval (current status: {user.status.value})"
        raise UserAdminError(400, msg)

    user.status = UserStatus.ACTIVE
    db.commit()
    db.refresh(user)

    logger.info("User approved: %s by %s", user.username, actor.username)

    return user


def reset_password(db: Session, user: User, password: str, *, actor: User) -> None:
    """Set a user's password. No current password needed, this is an admin act."""
    user.password_hash = hash_password(password)
    db.commit()

    # Revoke all of the target's sessions so the old password's holder is out.
    # A store outage must not undo the committed reset.
    try:
        session_module.get_session_store().delete_user_sessions(user.id)
    except session_module.STORE_TRANSIENT_ERRORS:
        logger.exception("Could not revoke sessions after password reset")

    logger.info("Password reset for %s by %s", user.username, actor.username)


def disable_user(db: Session, user: User, *, actor: User) -> User:
    """Block a user's login and revoke their sessions. Also serves as reject.

    Commits the status change before revoking sessions, so a store outage
    can't undo the disable, only leave an already-open session live a little
    longer.
    """
    if _is_last_admin(db, user):
        raise UserAdminError(409, "Cannot disable the last admin")
    if user.id == actor.id:
        raise UserAdminError(400, "Cannot disable your own account")

    user.status = UserStatus.DISABLED
    db.commit()
    db.refresh(user)

    try:
        session_module.get_session_store().delete_user_sessions(user.id)
    except session_module.STORE_TRANSIENT_ERRORS:
        logger.warning(
            "Could not revoke sessions after disabling user",
            exc_info=True,
            extra={"user_id": str(user.id)},
        )

    logger.info("User disabled: %s by %s", user.username, actor.username)
    return user


def enable_user(db: Session, user: User, *, actor: User) -> User:
    """Return a disabled user to active. Role is untouched."""
    if user.status != UserStatus.DISABLED:
        msg = f"User is not disabled (current status: {user.status.value})"
        raise UserAdminError(400, msg)

    user.status = UserStatus.ACTIVE
    db.commit()
    db.refresh(user)

    logger.info("User enabled: %s by %s", user.username, actor.username)
    return user


def _sole_owned_project_count(db: Session, user: User) -> int:
    """How many projects ``user`` is the only OWNER member of.

    Ownership lives only in ``project_members`` now, so this is the whole
    check, a project where ``user`` holds the OWNER role and no other row
    shares it.
    """
    owned = db.scalars(
        select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id, ProjectMember.role == ProjectRole.OWNER
        )
    ).all()
    if not owned:
        return 0

    other_owner_project_ids = set(
        db.scalars(
            select(ProjectMember.project_id).where(
                ProjectMember.project_id.in_(owned),
                ProjectMember.user_id != user.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        ).all()
    )
    sole_owned_ids = [p for p in owned if p not in other_owner_project_ids]
    return len(sole_owned_ids)


def delete_user(db: Session, user: User, *, actor: User) -> MessageResponse:
    """Delete a user and report it.

    Refuses while the user still owns a project outright, so nothing is left
    ownerless. Memberships and sessions in other projects follow FK cascades.
    Content the user created elsewhere stays, now unattributed.
    """
    if user.id == actor.id:
        raise UserAdminError(400, "Cannot delete yourself")

    still_owned = _sole_owned_project_count(db, user)
    if still_owned:
        msg = f"User still owns {still_owned} project(s)"
        raise UserAdminError(409, msg)

    username = user.username
    db.delete(user)
    db.commit()

    logger.info("User deleted: %s by %s", username, actor.username)

    return MessageResponse(message=f"User {username} deleted successfully")


def get_user_or_raise(db: Session, user_id: UUID) -> User:
    """Fetch a user by id, refusing with 404 if it does not exist."""
    user = db.get(User, user_id)
    if user is None:
        raise UserAdminError(404, "User not found")
    return user


def set_backend_allowlist(
    db: Session,
    backend: ComputeBackendRow,
    *,
    user_ids: list[UUID],
    actor: User,
) -> BackendResponse:
    """Replace ``backend``'s whole allowlist atomically.

    An unknown id 404s before anything is written. An empty list clears the
    allowlist, reopening the backend to every member. The audit event fires
    only when the set actually changed.
    """
    unique_ids = list(dict.fromkeys(user_ids))
    users = [get_user_or_raise(db, user_id) for user_id in unique_ids]

    current_ids = set(backend.allowlist_user_ids)
    new_ids = set(unique_ids)
    added = new_ids - current_ids
    removed = current_ids - new_ids

    backend.allowlist_users = users
    db.commit()
    db.refresh(backend)

    if added or removed:
        audit_backend_event(
            "backend.allowlist_changed",
            actor=actor,
            backend=backend,
            added=",".join(str(user_id) for user_id in sorted(added)),
            removed=",".join(str(user_id) for user_id in sorted(removed)),
        )

    return backend_response(backend)


def permissions_catalogue() -> PermissionsResponse:
    """Every permission and what each role is granted."""
    return PermissionsResponse(
        permissions=[p.value for p in Permission],
        role_permissions={
            role.value: [p.value for p in perms]
            for role, perms in get_role_permissions().items()
        },
    )
