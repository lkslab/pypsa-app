"""Redis-based session management"""

import logging
import secrets
from functools import lru_cache
from typing import Any, cast
from urllib.parse import urlparse
from uuid import UUID

from starlette.requests import Request
from starlette.responses import Response

from pypsa_app.backend.cache import REDIS_AVAILABLE
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

if REDIS_AVAILABLE:
    import redis

try:
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError
except ImportError:
    # redis ships in the `full` extra. Without it there is no session store to
    # go down, so these only need to be types an except clause can name.
    class RedisConnectionError(Exception):  # type: ignore[no-redef]
        """Placeholder for redis.exceptions.ConnectionError."""

    class RedisTimeoutError(Exception):  # type: ignore[no-redef]
        """Placeholder for redis.exceptions.TimeoutError."""


# A store outage that a caller may choose to tolerate. redis-py's ConnectionError
# descends from RedisError, not the builtin, so the builtin would catch nothing.
STORE_TRANSIENT_ERRORS = (RedisConnectionError, RedisTimeoutError, OSError)

logger = logging.getLogger(__name__)


class SessionStore:
    """Redis-based session storage for user authentication"""

    def __init__(self) -> None:
        """Initialize Redis connection for sessions"""
        if not REDIS_AVAILABLE:
            msg = "Redis is required for authentication but is not installed"
            raise RuntimeError(msg)

        # redis-py types sync client methods as Awaitable | Any. Annotate as Any
        # so call sites here don't each have to unwrap it.
        self.redis_client: Any = redis.Redis.from_url(
            cast("str", settings.redis_url), decode_responses=True
        )
        logger.info(
            "Session store initialized",
            extra={
                "redis_url": settings.redis_url,
                "session_ttl": settings.session_ttl,
            },
        )

    @staticmethod
    def _user_index_key(user_id: UUID | str) -> str:
        """Redis set holding every live session id for one user."""
        return f"user_sessions:{user_id}"

    def create_session(self, user_id: UUID) -> str:
        """Open a session, returning the id to hand back as the cookie."""
        session_id = secrets.token_urlsafe(32)
        session_key = f"session:{session_id}"

        self.redis_client.setex(session_key, settings.session_ttl, str(user_id))
        self.redis_client.sadd(self._user_index_key(user_id), session_id)

        logger.info(
            "Session created",
            extra={
                "user_id": str(user_id),
                "session_ttl": settings.session_ttl,
            },
        )

        return session_id

    def get_user_id(self, session_id: str) -> UUID | None:
        """The signed-in user's id, or None once the session has expired."""
        session_key = f"session:{session_id}"
        user_id_str = self.redis_client.get(session_key)

        if user_id_str:
            return UUID(user_id_str)

        return None

    def delete_session(self, session_id: str) -> bool:
        """Log out. False when the session had already expired or gone."""
        session_key = f"session:{session_id}"
        # Read the owner first so the per-user index can be pruned too.
        user_id = self.redis_client.get(session_key)
        deleted: int = self.redis_client.delete(session_key)

        if user_id:
            self.redis_client.srem(self._user_index_key(user_id), session_id)
        if deleted:
            logger.info("Session deleted")

        return deleted > 0

    def delete_user_sessions(
        self, user_id: UUID, *, except_session_id: str | None = None
    ) -> int:
        """Revoke every session for a user, returning the count revoked.

        Used after a password reset or change. Deleting an already-expired key is
        a harmless no-op, and stale ids left in the index are fine.
        """
        index_key = self._user_index_key(user_id)
        session_ids = self.redis_client.smembers(index_key)

        revoked = 0
        for session_id in session_ids:
            if session_id == except_session_id:
                continue
            self.redis_client.delete(f"session:{session_id}")
            self.redis_client.srem(index_key, session_id)
            revoked += 1

        if revoked:
            logger.info(
                "User sessions revoked",
                extra={"user_id": str(user_id), "revoked": revoked},
            )
        return revoked

    def touch(self, session_id: str) -> None:
        """Slide the expiry back to the full TTL, but only past the half-life.

        One TTL read then a conditional EXPIRE, so a busy session is not
        re-written on every request. Redis answers -2 for a missing key and -1
        for a key with no expiry; neither is ours to extend.
        """
        session_key = f"session:{session_id}"
        remaining = self.redis_client.ttl(session_key)

        if remaining < 0:
            return

        if remaining < settings.session_ttl // 2:
            self.redis_client.expire(session_key, settings.session_ttl)
            logger.debug(
                "Session expiry slid",
                extra={"session_ttl": settings.session_ttl},
            )

    def ping(self) -> bool:
        """Check if Redis is accessible"""
        try:
            return bool(self.redis_client.ping())
        except Exception:
            logger.debug("Redis ping failed", exc_info=True)
            return False


# The process's session store, built lazily on first use.
@lru_cache(maxsize=1)
def get_session_store() -> SessionStore:
    """The process's session store, connected on first use.

    Same shape as get_engine and get_cache_service. It used to be a global that
    main.py assigned into during startup, so every caller depended on boot order
    and anything that skipped the lifespan got a RuntimeError.
    """
    return SessionStore()


def _cookie_secure(base_url: str) -> bool:
    """Whether the session cookie must be Secure. Off only for localhost dev."""
    is_localhost = urlparse(base_url).hostname in ("localhost", "127.0.0.1", "::1")
    return not is_localhost


def request_session_id(request: Request) -> str | None:
    """The session id the request's cookie carries, if any."""
    return request.cookies.get(SESSION_COOKIE_NAME)


def attach_session_cookie[R: Response](
    response: R, user_id: UUID, *, base_url: str | None = None
) -> R:
    """Set the session cookie on any Response (JSON or Redirect).

    A session cookie with no Max-Age: the browser drops it when it closes, and
    the Redis TTL (slid by touch) is the sole expiry authority. ``base_url``
    defaults to the configured one.
    """
    store = get_session_store()
    session_id = store.create_session(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=_cookie_secure(base_url or settings.base_url),
        samesite="lax",
    )
    return response


def clear_session_cookie[R: Response](response: R, *, base_url: str | None = None) -> R:
    """Delete the session cookie with the same attributes attach set."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=_cookie_secure(base_url or settings.base_url),
        samesite="lax",
    )
    return response
