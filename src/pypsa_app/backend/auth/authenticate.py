"""Identity resolution: session lookup and auth-disabled mode."""

import logging
from functools import lru_cache
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.credentials import verify_scoped_credential
from pypsa_app.backend.auth.session import STORE_TRANSIENT_ERRORS, get_session_store
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _auth_disabled_user_id() -> UUID | None:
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


def get_auth_disabled_user() -> User | None:
    """The implicit caller when authentication is disabled.

    Only the id is cached; the row is re-read each call so a role change is
    never masked by a stale ORM object held across requests.
    """
    user_id = _auth_disabled_user_id()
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


def resolve_current_user(request: Request, db: Session) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Raises 503 in one case only: the session store itself is unreachable. An
    outage there cannot be told apart from a signed-out user, and answering None
    would silently log everyone out.

    Identity is resolved once per request and only the user *id* is cached on
    request.state, so a second call (a route dependency after the rate-limit
    middleware) re-reads the row from its own session rather than handing back a
    detached one from a session that has since closed.
    """
    if hasattr(request.state, "user_id"):
        user_id = request.state.user_id
        return db.get(User, user_id) if user_id is not None else None

    user = _resolve_identity(request, db)
    request.state.user_id = user.id if user is not None else None
    return user


def _resolve_bearer(request: Request, db: Session, token: str) -> User:
    credential = verify_scoped_credential(token)
    user = db.get(User, credential.user_id) if credential is not None else None
    if credential is None or user is None:
        raise HTTPException(401, "Invalid credential")
    request.state.credential = credential
    return user


def _resolve_identity(request: Request, db: Session) -> User | None:
    """Resolve identity from a bearer credential, the auth-disabled user or a
    session cookie, in that order.

    The bearer is checked first so local mode is scoped too, and an invalid one
    is a hard 401 that never falls through to the cookie or the system user.
    """
    authorization = request.headers.get("authorization")
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            return _resolve_bearer(request, db, token.strip())

    disabled_user = get_auth_disabled_user()
    if disabled_user is not None:
        return disabled_user

    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id:
        try:
            session_store = get_session_store()
            user_id = session_store.get_user_id(session_id)

            if user_id:
                user = db.get(User, user_id)
                if user:
                    session_store.touch(session_id)
                    logger.debug(
                        "User authenticated: %s (role: %s)",
                        user.username,
                        user.role,
                    )
                    return user
                logger.warning("Session references non-existent user: %s", user_id)
            else:
                logger.debug("Session not found or expired")

        # redis-py's ConnectionError descends from RedisError, not from the
        # builtin of the same name, so catching the builtin caught nothing and a
        # Redis outage surfaced as a 500 instead of the 503 below.
        except STORE_TRANSIENT_ERRORS as e:
            logger.exception("Session store connection error")
            raise HTTPException(
                status_code=503,
                detail="Authentication service temporarily unavailable."
                " Please try again.",
            ) from e

    return None
