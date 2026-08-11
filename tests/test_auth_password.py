"""Tests for demo-mode password authentication."""

import inspect
import secrets
import uuid
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.auth.session as session_module
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.auth.password import DEMO_EMAIL, DEMO_PASSWORD
from pypsa_app.backend.auth.session import SessionStore
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole


class _FakeSessionStore:
    """In-memory stand-in for the Redis-backed SessionStore.

    The contract tests below hold its surface to the real class, so a change to
    SessionStore that this fake does not mirror fails here rather than shipping.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, UUID] = {}

    def create_session(self, user_id: UUID) -> str:
        session_id = secrets.token_urlsafe(16)
        self._sessions[session_id] = user_id
        return session_id

    def get_user_id(self, session_id: str) -> UUID | None:
        return self._sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None


def test_fake_store_signatures_match_the_real_store() -> None:
    """Every method the fake offers exists on SessionStore, same signature."""
    fake_methods = [
        name
        for name, member in vars(_FakeSessionStore).items()
        if not name.startswith("_") and inspect.isfunction(member)
    ]
    assert fake_methods, "fake session store lost its methods"

    for name in fake_methods:
        real = inspect.getattr_static(SessionStore, name, None)
        assert real is not None, f"SessionStore has no method {name!r}"
        assert inspect.signature(real) == inspect.signature(
            getattr(_FakeSessionStore, name)
        ), f"signature drift on {name!r}"


def test_fake_store_semantics_match_the_documented_real_ones() -> None:
    """Round-trip, miss returns None, double delete reports False."""
    store = _FakeSessionStore()
    user_id = uuid.uuid4()

    session_id = store.create_session(user_id)
    assert isinstance(session_id, str)
    assert store.get_user_id(session_id) == user_id
    assert store.get_user_id("expired") is None
    assert store.delete_session(session_id) is True
    assert store.get_user_id(session_id) is None
    assert store.delete_session(session_id) is False


@pytest.fixture
def demo_app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The auth router in a demo-mode deployment, with a fake session store."""
    # Both bindings: authenticate imported the name, and attach_session_cookie
    # calls the one in session.py.
    store = _FakeSessionStore()
    monkeypatch.setattr(authenticate_module, "get_session_store", lambda: store)
    monkeypatch.setattr(session_module, "get_session_store", lambda: store)

    return app_factory(
        (auth_router, "/auth"),
        auth_password_enabled=True,
        demo_mode=True,
    )


def _seed_demo_user() -> None:
    with new_session() as db:
        db.add(User(username="demo", role=UserRole.ADMIN))
        db.commit()


def test_demo_login_success(demo_app: FastAPI) -> None:
    _seed_demo_user()

    with TestClient(demo_app) as client:
        r = client.post(
            "/auth/login/password",
            json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
        )
        assert r.status_code == 200, r.text
        assert "pypsa_session" in r.cookies


def test_demo_login_wrong_password(demo_app: FastAPI) -> None:
    _seed_demo_user()

    with TestClient(demo_app) as client:
        r = client.post(
            "/auth/login/password",
            json={"email": DEMO_EMAIL, "password": "WRONG-pw"},
        )
        assert r.status_code == 401
        assert "pypsa_session" not in r.cookies


def test_demo_login_wrong_email(demo_app: FastAPI) -> None:
    _seed_demo_user()

    with TestClient(demo_app) as client:
        r = client.post(
            "/auth/login/password",
            json={"email": "nobody@example.com", "password": DEMO_PASSWORD},
        )
        assert r.status_code == 401


def test_demo_login_disabled_returns_400(app_factory) -> None:
    app = app_factory((auth_router, "/auth"))

    with TestClient(app) as client:
        r = client.post(
            "/auth/login/password",
            json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
        )
        assert r.status_code == 400
