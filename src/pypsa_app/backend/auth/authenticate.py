"""Identity resolution: session cookie and auth-disabled mode."""

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.session import STORE_TRANSIENT_ERRORS, get_session_store
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


def _lookup_auth_disabled_user_id() -> UUID | None:
    """The system user's id when auth is off, looked up once.

    Returns None when auth is enabled. The system user itself is created at boot
    by ensure_system_user; this only looks it up lazily, like the other getters,
    rather than being written in as a boot-time side effect.
    """
    if settings.auth_enabled:
        return None
    db = new_session()
    try:
        user = db.scalars(select(User).where(User.username == "system")).first()
        return user.id if user else None
    finally:
        db.close()


auth_disabled_user_id: Holder[UUID | None] = Holder(_lookup_auth_disabled_user_id)


def get_auth_disabled_user() -> User | None:
    """The implicit caller when authentication is disabled.

    Only the id is cached; the row is re-read each call so a role change is
    never masked by a stale ORM object held across requests.
    """
    user_id = auth_disabled_user_id.current()
    if user_id is None:
        return None
    db = new_session()
    try:
        return db.get(User, user_id)
    finally:
        db.close()


def ensure_system_user(db: Session) -> User:
    """Return the system admin user, creating it if missing.

    Only callable when authentication is disabled.
    """
    if settings.auth_enabled:
        msg = "Cannot create system user when authentication is enabled"
        raise RuntimeError(msg)
    system_user = db.scalars(select(User).where(User.username == "system")).first()
    if not system_user:
        system_user = User(
            username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE
        )
        db.add(system_user)
        db.commit()
        db.refresh(system_user)
    return system_user


def resolve_current_user(db: Session, session_id: str | None) -> User | None:
    """Return the signed-in user, or None when there is no valid identity.

    Raises `UnavailableError` when the session store is unreachable, since None
    would silently log everyone out.
    """
    disabled_user = get_auth_disabled_user()
    if disabled_user is not None:
        return disabled_user

    if not session_id:
        return None

    try:
        session_store = get_session_store()
        user_id = session_store.get_user_id(session_id)

        if user_id:
            user = db.get(User, user_id)
            if user:
                session_store.touch(session_id)
                logger.debug(
                    "User authenticated: %s (role: %s)", user.username, user.role
                )
                return user
            logger.warning("Session references non-existent user: %s", user_id)
        else:
            logger.debug("Session not found or expired")

    # redis-py's ConnectionError is not the builtin, so catch the store errors.
    except STORE_TRANSIENT_ERRORS as e:
        logger.exception("Session store connection error")
        msg = "Authentication service temporarily unavailable. Please try again."
        raise UnavailableError(msg) from e

    return None
