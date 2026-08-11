"""Redis-based session management"""

import logging
import secrets
from functools import lru_cache
from urllib.parse import urlparse
from uuid import UUID

from starlette.responses import Response

from pypsa_app.backend.cache import REDIS_AVAILABLE
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

if REDIS_AVAILABLE:
    import redis

logger = logging.getLogger(__name__)


class SessionStore:
    """Redis-based session storage for user authentication"""

    def __init__(self) -> None:
        """Initialize Redis connection for sessions"""
        if not REDIS_AVAILABLE:
            msg = "Redis is required for authentication but is not installed"
            raise RuntimeError(msg)

        self.redis_client = redis.from_url(settings.redis_url, decode_responses=True)
        logger.info(
            "Session store initialized",
            extra={
                "redis_url": settings.redis_url,
                "session_ttl": settings.session_ttl,
            },
        )

    def create_session(self, user_id: UUID) -> str:
        """Open a session, returning the id to hand back as the cookie."""
        session_id = secrets.token_urlsafe(32)
        session_key = f"session:{session_id}"

        self.redis_client.setex(session_key, settings.session_ttl, str(user_id))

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
        deleted = self.redis_client.delete(session_key)

        if deleted:
            logger.info("Session deleted")

        return deleted > 0

    def refresh_session(self, session_id: str) -> bool:
        """Push the expiry back. False when there was no session to extend."""
        session_key = f"session:{session_id}"

        if not self.redis_client.exists(session_key):
            return False

        self.redis_client.expire(session_key, settings.session_ttl)

        logger.debug(
            "Session refreshed",
            extra={"session_ttl": settings.session_ttl},
        )

        return True

    def ping(self) -> bool:
        """Check if Redis is accessible"""
        try:
            return self.redis_client.ping()
        except Exception:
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


def attach_session_cookie[R: Response](
    response: R, user_id: UUID, *, base_url: str, ttl: int
) -> R:
    """Set the session cookie on any Response (JSON or Redirect)."""
    store = get_session_store()
    session_id = store.create_session(user_id)
    is_localhost = urlparse(base_url).hostname in ("localhost", "127.0.0.1", "::1")
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=not is_localhost,
        samesite="lax",
        max_age=ttl,
    )
    return response
