"""Users service: admin list/stats/create/role/approve/reset/disable/enable/delete,
plus user-backend assignment."""

import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    SnakedispatchBackend,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.schemas.auth import (
    UserCreate,
    UserListResponse,
    UserResponse,
    UserStatsResponse,
)
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.services.project import ensure_personal_project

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
        data=[UserResponse.model_validate(u) for u in users],
        meta=ListMeta.model_validate(list_meta(total, filters, len(users))),
    )


def user_stats(db: Session, user: User) -> UserStatsResponse:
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

    candidates = [
        user.last_login,
        max_network_created,
        max_run_created,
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


def create_user(db: Session, body: UserCreate, *, actor: User) -> User:
    """Create an active user with a password. MEMBER or ADMIN, admin's choice."""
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
    ensure_personal_project(db, user)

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

    Refuses to disable the last admin or the caller's own account. The status
    change commits before sessions are revoked, so a store outage never undoes
    the disable, it only leaves an already-open session live a little longer.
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


def _still_owned_non_personal_project_count(db: Session, user: User) -> int:
    """How many non-personal projects ``user`` still has an ownership stake in.

    Two ways a project counts, and either is enough on its own. ``user``
    created it (``Project.user_id``): that FK carries ``ondelete=CASCADE``
    unconditionally, so it would hard-delete the project (and everything in
    it, skipping ``delete_project_cascade``'s own cleanup) the moment the user
    goes, no matter how many other OWNER membership rows sit on it. Or
    ``user`` holds the *only* OWNER membership row on a project created by
    someone else, which would leave it ownerless. The personal project is
    excluded either way: it cascades away with the account by design.
    """
    created = set(
        db.scalars(
            select(Project.id).where(
                Project.user_id == user.id, Project.is_personal.is_(False)
            )
        ).all()
    )

    owned = db.scalars(
        select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id, ProjectMember.role == ProjectRole.OWNER
        )
    ).all()
    sole_owned: set[UUID] = set()
    if owned:
        other_owner_project_ids = set(
            db.scalars(
                select(ProjectMember.project_id).where(
                    ProjectMember.project_id.in_(owned),
                    ProjectMember.user_id != user.id,
                    ProjectMember.role == ProjectRole.OWNER,
                )
            ).all()
        )
        candidates = [p for p in owned if p not in other_owner_project_ids]
        if candidates:
            sole_owned = set(
                db.scalars(
                    select(Project.id).where(
                        Project.id.in_(candidates), Project.is_personal.is_(False)
                    )
                ).all()
            )

    return len(created | sole_owned)


def delete_user(db: Session, user: User, *, actor: User) -> str:
    """Delete a user and return the deleted username.

    Refuses while the user still owns a non-personal project (see
    ``_still_owned_non_personal_project_count``): the personal one cascades
    away with the account since it is theirs alone by construction, but
    nothing else is left ownerless, or worse, silently destroyed by the
    ``projects.user_id`` cascade out from under a co-owner.
    """
    if user.id == actor.id:
        raise UserAdminError(400, "Cannot delete yourself")

    still_owned = _still_owned_non_personal_project_count(db, user)
    if still_owned:
        msg = f"User still owns {still_owned} project(s)"
        raise UserAdminError(409, msg)

    username = user.username
    db.delete(user)
    db.commit()

    logger.info("User deleted: %s by %s", username, actor.username)

    return username


def get_backend_or_raise(db: Session, backend_id: UUID) -> SnakedispatchBackend:
    """Fetch a backend by id, refusing with 404 if it does not exist."""
    backend = db.get(SnakedispatchBackend, backend_id)
    if backend is None:
        raise UserAdminError(404, "Backend not found")
    return backend


def get_user_or_raise(db: Session, user_id: UUID) -> User:
    """Fetch a user by id, refusing with 404 if it does not exist."""
    user = db.get(User, user_id)
    if user is None:
        raise UserAdminError(404, "User not found")
    return user


def assign_backend(db: Session, user: User, backend: SnakedispatchBackend) -> None:
    """Link a user to a backend. Refuses if the pair already exists."""
    if backend in user.backends:
        msg = "User already assigned to this backend"
        raise UserAdminError(409, msg)

    user.backends.append(backend)
    db.commit()

    logger.info("User %s assigned to backend %s", user.username, backend.name)


def unassign_backend(db: Session, user: User, backend: SnakedispatchBackend) -> None:
    """Unlink a user from a backend. Refuses if the pair does not exist."""
    if backend not in user.backends:
        msg = "User is not assigned to this backend"
        raise UserAdminError(404, msg)

    user.backends.remove(backend)
    db.commit()

    logger.info("User %s unassigned from backend %s", user.username, backend.name)
