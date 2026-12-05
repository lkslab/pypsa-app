"""In-memory stand-in for the Redis-backed `SessionStore`."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.settings import settings
from tests.support.fakes.redis import FakeRedis

if TYPE_CHECKING:
    from uuid import UUID


class FakeSessionStore:
    """Session bookkeeping without Redis, over a `FakeRedis` unless given a client.

    Mirrors the public surface (create_session, get_user_id, touch,
    delete_session, delete_user_sessions, ping) and tracks a per-session
    remaining TTL so touch's half-life rule is observable without a Redis server.
    """

    def __init__(self, ttl: int | None = None, redis_client: Any = None) -> None:
        self.ttl = ttl if ttl is not None else settings.session_ttl
        # session_id -> (user_id, remaining_ttl_seconds)
        self._sessions: dict[str, tuple[UUID, int]] = {}
        self.expire_calls = 0
        # oidc.py's flow-state store reaches through `get_session_store().redis_client`.
        self.redis_client = redis_client if redis_client is not None else FakeRedis()

    def create_session(self, user_id: UUID) -> str:
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = (user_id, self.ttl)
        return session_id

    def get_user_id(self, session_id: str) -> UUID | None:
        entry = self._sessions.get(session_id)
        return entry[0] if entry else None

    def ttl_of(self, session_id: str) -> int:
        """Remaining TTL, or -2 for an unknown session (Redis's convention)."""
        entry = self._sessions.get(session_id)
        return entry[1] if entry else -2

    def set_ttl(self, session_id: str, remaining: int) -> None:
        """Test hook: force the remaining TTL to a known value."""
        user_id, _ = self._sessions[session_id]
        self._sessions[session_id] = (user_id, remaining)

    def touch(self, session_id: str) -> None:
        entry = self._sessions.get(session_id)
        if entry is None:
            return
        user_id, remaining = entry
        if remaining < 0:
            return
        if remaining < self.ttl // 2:
            self._sessions[session_id] = (user_id, self.ttl)
            self.expire_calls += 1

    def delete_session(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None

    def delete_user_sessions(
        self, user_id: UUID, *, except_session_id: str | None = None
    ) -> int:
        to_revoke = [
            sid
            for sid, (uid, _) in self._sessions.items()
            if uid == user_id and sid != except_session_id
        ]
        for sid in to_revoke:
            del self._sessions[sid]
        return len(to_revoke)

    def ping(self) -> bool:
        return True
