"""Identity resolution: API key validation, session lookup, auth-disabled mode."""

import logging
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.auth.service_accounts import hash_api_key
from pypsa_app.backend.auth.session import STORE_TRANSIENT_ERRORS, get_session_store
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ApiKey, User, UserRole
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


def login_capable_user_exists(db: Session) -> bool:
    """Whether any user can actually sign in.

    The implicit system user seeded by local mode carries no password hash and
    must not count, or a database that once ran local mode would suppress the
    first-run setup page forever.
    """
    return (
        db.scalar(select(User.id).where(User.password_hash.is_not(None)).limit(1))
        is not None
    )


def ensure_system_user(db: Session) -> User:
    """Return the system admin user, creating it if missing.

    Only callable when authentication is disabled.
    """
    if settings.auth_enabled:
        msg = "Cannot create system user when authentication is enabled"
        raise RuntimeError(msg)
    system_user = db.scalars(select(User).where(User.username == "system")).first()
    if not system_user:
        system_user = User(username="system", role=UserRole.ADMIN)
        db.add(system_user)
        db.commit()
        db.refresh(system_user)
    return system_user


def ensure_demo_user(db: Session) -> User:
    """Return the shared demo user, creating or healing it.

    A plain role-`user` account with the configured demo password. Idempotent
    and self-healing: re-hashes when the password changed, demotes a legacy admin
    row, and writes only when something actually changes.
    """
    demo_user = db.scalars(
        select(User).where(User.username == settings.demo_username)
    ).first()
    if not demo_user:
        demo_user = User(
            username=settings.demo_username,
            role=UserRole.USER,
            password_hash=hash_password(settings.demo_password),
        )
        db.add(demo_user)
        db.commit()
        db.refresh(demo_user)
        return demo_user

    changed = False
    if demo_user.role != UserRole.USER:
        demo_user.role = UserRole.USER
        changed = True
    if demo_user.password_hash is None or not verify_password(
        settings.demo_password, demo_user.password_hash
    ):
        demo_user.password_hash = hash_password(settings.demo_password)
        changed = True
    if changed:
        db.commit()
        db.refresh(demo_user)
    return demo_user


def _as_utc(dt: datetime) -> datetime:
    """Treat a naive timestamp as UTC. SQLite returns datetimes without tzinfo."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _authenticate_api_key(token: str, db: Session) -> User | None:
    """Authenticate a Bearer token and return the linked user, or None."""
    key_hash = hash_api_key(token)
    api_key = db.scalars(select(ApiKey).where(ApiKey.key_hash == key_hash)).first()
    if not api_key:
        return None

    now = datetime.now(UTC)

    if api_key.expires_at is not None and _as_utc(api_key.expires_at) < now:
        return None

    # Debounce last_used_at to avoid a write on every request. Persist it on a
    # dedicated short-lived session. This is identity resolution, not the
    # request's own work, so it must not commit whatever else the caller's
    # session holds, and a flush on that session never lands (it rolls back).
    last_used = api_key.last_used_at
    if not last_used or (now - _as_utc(last_used)) > timedelta(minutes=5):
        with new_session() as write_db:
            write_db.execute(
                update(ApiKey).where(ApiKey.id == api_key.id).values(last_used_at=now)
            )
            write_db.commit()

    return api_key.owner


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


def _resolve_identity(request: Request, db: Session) -> User | None:
    """Resolve identity from the auth-disabled user, a session cookie, or a key."""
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

    # No valid session, try API key via Bearer token
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:]
        user = _authenticate_api_key(token, db)
        if user is not None:
            return user

    return None
