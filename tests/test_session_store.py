"""The opaque-Redis session layer: sliding expiry and identity resolution.

touch() slides a session's TTL back to the full window, but only once it has
passed the half-life, so a busy session is not re-written on every request.
resolve_current_user answers from the session id alone.
"""

import uuid
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.auth import authenticate
from pypsa_app.backend.auth.session import SessionStore
from pypsa_app.backend.database import new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.helpers.settings import settings_override


class _FakeRedis:
    """Records the ttl/expire calls SessionStore.touch makes."""

    def __init__(self, ttl: int) -> None:
        self._ttl = ttl
        self.expire_call: tuple[str, int] | None = None

    def ttl(self, key: str) -> int:
        return self._ttl

    def expire(self, key: str, ttl: int) -> None:
        self.expire_call = (key, ttl)


def _store_with(ttl: int) -> tuple[SessionStore, _FakeRedis]:
    """A real SessionStore wired to a fake redis client (no server needed)."""
    fake = _FakeRedis(ttl)
    store = SessionStore.__new__(SessionStore)
    store.redis_client = fake  # type: ignore[assignment]
    return store, fake


class _FakeRedisKV:
    """In-memory redis supporting the kv + set ops SessionStore uses."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    def setex(self, key: str, ttl: int, value: str) -> None:
        self.kv[key] = value

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def delete(self, key: str) -> int:
        return 1 if self.kv.pop(key, None) is not None else 0

    def sadd(self, key: str, member: str) -> None:
        self.sets.setdefault(key, set()).add(member)

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def srem(self, key: str, member: str) -> None:
        self.sets.get(key, set()).discard(member)


def _kv_store() -> tuple[SessionStore, _FakeRedisKV]:
    """A real SessionStore over an in-memory kv+set fake."""
    fake = _FakeRedisKV()
    store = SessionStore.__new__(SessionStore)
    store.redis_client = fake  # type: ignore[assignment]
    return store, fake


@pytest.fixture
def migrated_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A migrated sqlite database, isolated per test."""
    url = f"sqlite:///{tmp_path}/test.db"
    monkeypatch.setattr(settings_module.settings, "database_url", url)
    run_migrations()


def _make_user(username: str, role: UserRole) -> "UUID":  # noqa: F821
    with new_session() as s:
        user = User(username=username, role=role)
        s.add(user)
        s.commit()
        s.refresh(user)
        return user.id


# --- SessionStore.touch half-life rule --------------------------------------


def test_touch_does_not_refresh_when_ttl_is_above_half(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)
    store, fake = _store_with(ttl=600)  # above half of 1000

    store.touch("some-session")

    assert fake.expire_call is None


def test_touch_refreshes_when_ttl_is_below_half(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)
    store, fake = _store_with(ttl=400)  # below half of 1000

    store.touch("some-session")

    assert fake.expire_call == ("session:some-session", 1000)


@pytest.mark.parametrize("missing_ttl", [-2, -1])
def test_touch_ignores_a_missing_or_persistent_session(
    monkeypatch: pytest.MonkeyPatch, missing_ttl: int
) -> None:
    """-2 is no key, -1 is a key with no expiry. Neither is ours to extend."""
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)
    store, fake = _store_with(ttl=missing_ttl)

    store.touch("some-session")

    assert fake.expire_call is None


def test_refresh_session_is_gone() -> None:
    """touch replaced it; nothing should still call the old name."""
    assert not hasattr(SessionStore, "refresh_session")


# --- SessionStore per-user session index ------------------------------------


def test_delete_user_sessions_revokes_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)

    store, _ = _kv_store()
    uid = uuid.uuid4()
    first = store.create_session(uid)
    second = store.create_session(uid)

    revoked = store.delete_user_sessions(uid)

    assert revoked == 2
    assert store.get_user_id(first) is None
    assert store.get_user_id(second) is None


def test_delete_user_sessions_respects_except(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)

    store, _ = _kv_store()
    uid = uuid.uuid4()
    keep = store.create_session(uid)
    drop = store.create_session(uid)

    revoked = store.delete_user_sessions(uid, except_session_id=keep)

    assert revoked == 1
    assert store.get_user_id(keep) == uid
    assert store.get_user_id(drop) is None


def test_delete_session_prunes_the_user_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A logged-out session leaves no stale id for delete_user_sessions to chase."""
    monkeypatch.setattr(settings_module.settings, "session_ttl", 1000)

    store, fake = _kv_store()
    uid = uuid.uuid4()
    session_id = store.create_session(uid)

    assert store.delete_session(session_id) is True
    assert session_id not in fake.smembers(f"user_sessions:{uid}")
    assert store.delete_user_sessions(uid) == 0


# --- resolve_current_user over a session id ---------------------------------


def test_authenticated_request_slides_expiry(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    uid = _make_user("alice", UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)
    fake_session_store.set_ttl(session_id, 10)  # well under the half-life

    with new_session() as db:
        resolved = authenticate.resolve_current_user(db, session_id)

    assert resolved is not None
    assert resolved.username == "alice"
    assert fake_session_store.ttl_of(session_id) == fake_session_store.ttl


def test_authenticated_request_does_not_slide_a_fresh_session(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    uid = _make_user("alice", UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)  # starts at full TTL

    with new_session() as db:
        authenticate.resolve_current_user(db, session_id)

    assert fake_session_store.expire_calls == 0


def test_role_change_is_visible_on_the_next_request(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    uid = _make_user("bob", UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)

    with new_session() as db:
        first = authenticate.resolve_current_user(db, session_id)
        assert first is not None
        assert first.role == UserRole.MEMBER

    with new_session() as s:
        s.get(User, uid).role = UserRole.ADMIN
        s.commit()

    with new_session() as db:
        second = authenticate.resolve_current_user(db, session_id)
        assert second is not None
        assert second.role == UserRole.ADMIN


def test_session_store_needs_redis() -> None:
    settings_override(mode="local")

    with pytest.raises(RuntimeError, match="needs Redis"):
        SessionStore()


def test_no_session_id_is_signed_out(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    with new_session() as db:
        assert authenticate.resolve_current_user(db, None) is None


def test_unknown_session_id_is_signed_out(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    with new_session() as db:
        assert authenticate.resolve_current_user(db, "no-such-session") is None


def test_auth_off_resolves_the_system_user_whatever_the_id(
    migrated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = _make_user("system", UserRole.ADMIN)
    with new_session() as s:
        expected = s.get(User, system)
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: expected)
    with new_session() as db:
        assert authenticate.resolve_current_user(db, None) is expected
        assert authenticate.resolve_current_user(db, "junk") is expected


def test_dependency_caches_the_id_and_rereads_the_row(
    migrated_db, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The middleware resolves first and closes its db; the route dep resolves
    again with its own. The route must get a live row from its own session, not
    the detached one the middleware left behind."""
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    uid = _make_user("carol", UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)
    seen: list[User | None] = []
    states: list[object] = []

    app = FastAPI()

    @app.get("/who")
    def who(
        request: Request, db: Annotated[Session, Depends(get_db)]
    ) -> dict[str, str]:
        user = get_current_user_optional(request, db)
        states.append(request.state.user_id)
        with new_session() as other_db:
            again = get_current_user_optional(request, other_db)
            seen.extend([user, again])
            assert again is not None
            assert other_db.get(User, again.id) is again
        return {}

    client = TestClient(app, cookies={SESSION_COOKIE_NAME: session_id})
    assert client.get("/who").status_code == 200
    assert states == [uid]
    first, second = seen
    assert first is not None
    assert second is not first
    assert second.id == first.id
    assert second.username == "carol"
