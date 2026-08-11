"""Identity resolution: API key validation, session lookup, auth-disabled mode."""

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

try:
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError
except ImportError:
    # redis ships in the `full` extra. Without it there is no session store to
    # go down, so these only need to be types the except clause can name.
    class RedisConnectionError(Exception):  # type: ignore[no-redef]
        """Placeholder for redis.exceptions.ConnectionError."""

    class RedisTimeoutError(Exception):  # type: ignore[no-redef]
        """Placeholder for redis.exceptions.TimeoutError."""


from pypsa_app.backend.auth.password import DEMO_USERNAME
from pypsa_app.backend.auth.session import get_session_store
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ApiKey, User, UserRole
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_auth_disabled_user() -> User | None:
    """The implicit caller when authentication is disabled, resolved once.

    Returns None when auth is enabled. The system user itself is created at boot
    by ensure_system_user; this only looks it up lazily, like the other getters,
    rather than being written in as a boot-time side effect.
    """
    if settings.auth_enabled:
        return None
    db = new_session()
    try:
        return db.scalars(select(User).where(User.username == "system")).first()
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
        system_user = User(username="system", role=UserRole.ADMIN)
        db.add(system_user)
        db.commit()
        db.refresh(system_user)
    return system_user


def ensure_demo_user(db: Session) -> User:
    """Return the shared demo user, creating it if missing."""
    demo_user = db.scalars(select(User).where(User.username == DEMO_USERNAME)).first()
    if not demo_user:
        demo_user = User(username=DEMO_USERNAME, role=UserRole.ADMIN)
        db.add(demo_user)
        db.commit()
        db.refresh(demo_user)
    return demo_user


def hash_api_key(token: str) -> str:
    """SHA-256 hash of a raw API key token."""
    return hashlib.sha256(token.encode()).hexdigest()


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

    # Debounce last_used_at updates to avoid a write on every request
    last_used = api_key.last_used_at
    if not last_used or (now - _as_utc(last_used)) > timedelta(minutes=5):
        api_key.last_used_at = now
        db.commit()

    return api_key.owner


def resolve_current_user(request: Request, db: Session) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Raises 503 in one case only: the session store itself is unreachable. An
    outage there cannot be told apart from a signed-out user, and answering None
    would silently log everyone out.
    """
    # Reuse the user already resolved by the rate limit middleware
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached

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
        except (RedisConnectionError, RedisTimeoutError, OSError) as e:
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
