"""Auth service: setup, register, login, sign-out, and password change."""

import logging
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.database import SweepLock, advisory_xact_lock, begin_write
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    UnauthenticatedError,
)
from pypsa_app.backend.models import FederatedIdentity, User, UserRole, UserStatus
from pypsa_app.backend.schemas.auth import LoginRequest, RegisterRequest, SetupRequest
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class AccountPendingError(ForbiddenError):
    """The account exists but an admin has not approved it yet."""

    code = ErrorCode.ACCOUNT_PENDING

    def __init__(self) -> None:
        super().__init__("Your account is pending approval")


class AccountDisabledError(ForbiddenError):
    """The account was disabled by an admin."""

    code = ErrorCode.ACCOUNT_DISABLED

    def __init__(self) -> None:
        super().__init__("Your account is disabled")


@dataclass(frozen=True)
class Registration:
    """A newly registered pending user and the admins to notify."""

    user: User
    admin_emails: list[str]


# Verified against when the identifier matches no user, so a missing account
# costs the same argon2 work as a wrong password and cannot be timed apart.
_DUMMY_HASH = hash_password("timing-equalizer")
_INVALID_CREDENTIALS = "Invalid credentials"


def login_capable_user_exists(db: Session) -> bool:
    """Whether a user with a password, or an admin linked to an OIDC identity, exists.

    The implicit system user seeded by local mode has neither and must not count,
    or a database that once ran local mode would suppress the first-run setup page
    forever. Federated members do not count either, since a first admin is still
    needed to approve them.
    """
    federated_admin = (User.role == UserRole.ADMIN) & User.id.in_(
        select(FederatedIdentity.user_id)
    )
    return (
        db.scalar(
            select(User.id)
            .where(or_(User.password_hash.is_not(None), federated_admin))
            .limit(1)
        )
        is not None
    )


def setup(db: Session, body: SetupRequest) -> User:
    """Create the first admin while no login-capable user exists. 409 afterwards.

    The password-less system row from local mode does not count, so a reused
    database still reaches setup. A federated admin does count. ``db`` must have
    no transaction begun, setup takes the write lock up front.
    """
    # Serialize setups: a racing request waits here, then sees the first admin.
    # The unique constraints below stay as the backstop.
    begin_write(db)
    advisory_xact_lock(db, SweepLock.SETUP)
    if login_capable_user_exists(db):
        msg = "Setup has already been completed"
        raise ConflictError(msg)

    user = User(
        username=body.username,
        email=body.email,
        password_hash=hash_password(body.password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        msg = "Setup has already been completed"
        raise ConflictError(msg) from e
    db.refresh(user)
    return user


def register(db: Session, body: RegisterRequest) -> Registration:
    """Register an account. Pending admin approval, unless the instance skips it."""
    if not settings.auth_registration_enabled:
        msg = "Registration is disabled"
        raise ForbiddenError(msg)

    conflict = db.scalar(
        select(User).where(
            or_(User.username == body.username, User.email == body.email)
        )
    )
    if conflict is not None:
        msg = "Username or email is already taken"
        raise ConflictError(msg)

    status = (
        UserStatus.ACTIVE
        if not settings.auth_registration_approval
        else UserStatus.PENDING
    )
    user = User(
        username=body.username,
        email=body.email,
        password_hash=hash_password(body.password),
        status=status,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        msg = "Username or email is already taken"
        raise ConflictError(msg) from e
    db.refresh(user)

    # Nothing to approve once the account is already active.
    admin_emails: list[str] = []
    if status == UserStatus.PENDING:
        admin_emails = [
            e
            for e in db.scalars(
                select(User.email).where(
                    User.role == UserRole.ADMIN, User.email.is_not(None)
                )
            )
            if e is not None
        ]
    return Registration(user=user, admin_emails=admin_emails)


def login(db: Session, body: LoginRequest) -> User:
    """Sign in by username or email. 401 on bad creds, 403 for pending/disabled."""
    user = db.scalar(
        select(User).where(
            or_(User.username == body.identifier, User.email == body.identifier)
        )
    )
    if user is None or user.password_hash is None:
        # Still verify against a dummy hash so the timing matches a real miss.
        verify_password(body.password, _DUMMY_HASH)
        raise UnauthenticatedError(_INVALID_CREDENTIALS)
    if not verify_password(body.password, user.password_hash):
        raise UnauthenticatedError(_INVALID_CREDENTIALS)

    # Credentials are correct past this point, so account status is disclosed
    # only to whoever actually holds its password.
    require_active(user)

    record_login(db, user)
    return user


def record_login(db: Session, user: User) -> None:
    """Stamp the user's last login and commit it."""
    user.update_last_login()
    db.commit()


def require_active(user: User | None) -> User:
    """The user when active. 401 with no identity, 403 when pending or disabled."""
    if user is None:
        msg = "Authentication required"
        raise UnauthenticatedError(msg)
    if user.status == UserStatus.PENDING:
        raise AccountPendingError
    if user.status == UserStatus.DISABLED:
        raise AccountDisabledError
    return user


def sign_out(session_id: str | None) -> None:
    """Delete the session from the store. No-op when there is none."""
    if session_id:
        session_module.get_session_store().delete_session(session_id)


def change_password(
    db: Session,
    user: User,
    current_password: str,
    new_password: str,
    *,
    keep_session_id: str | None,
) -> None:
    """Change the user's password, then revoke the user's other sessions."""
    if user.password_hash is None or not verify_password(
        current_password, user.password_hash
    ):
        msg = "Current password is incorrect"
        raise ForbiddenError(msg)

    user.password_hash = hash_password(new_password)
    db.commit()

    # Log every other session for this user out, but keep the one that just
    # changed the password. A store outage must not undo the committed change.
    try:
        session_module.get_session_store().delete_user_sessions(
            user.id, except_session_id=keep_session_id
        )
    except session_module.STORE_TRANSIENT_ERRORS:
        logger.exception("Could not revoke other sessions after password change")
