"""Demo mode: a normal internal account logging in through /auth/login.

The demo user is a role-`user` account with a real password. It signs in via
the standard login endpoint, its session stays read-only through the demo
middleware, and seeding heals a stale password or a legacy admin row.
"""

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.alembic import run_migrations
from pypsa_app.backend.auth.authenticate import ensure_demo_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.ratelimit import get_limiter
from pypsa_app.backend.settings import API_V1_PREFIX, SESSION_COOKIE_NAME

LOGIN = f"{API_V1_PREFIX}/auth/login"


@pytest.fixture
def demo_app(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> Callable[..., FastAPI]:
    """Build a real demo-mode app on an isolated sqlite DB.

    Uses create_app so the demo read-only middleware is wired exactly as in
    production. Lifespan is never entered (no context manager), so tests seed the
    demo user themselves via ensure_demo_user.
    """

    def _make(**overrides: object) -> FastAPI:
        url = f"sqlite:///{tmp_path}/test.db"
        monkeypatch.setattr(settings_module.settings, "database_url", url)
        monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
        monkeypatch.setattr(settings_module.settings, "base_url", "http://localhost")
        monkeypatch.setattr(settings_module.settings, "mode", "server")
        monkeypatch.setattr(settings_module.settings, "demo_mode", True)
        for name, value in overrides.items():
            monkeypatch.setattr(settings_module.settings, name, value)
        run_migrations()
        monkeypatch.setattr(get_limiter(), "enabled", False)
        monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)
        return create_app(settings_module.settings)

    return _make


def _login_body() -> dict[str, str]:
    return {
        "identifier": settings_module.settings.demo_username,
        "password": settings_module.settings.demo_password,
    }


def test_demo_login_via_normal_endpoint(demo_app: Callable[..., FastAPI]) -> None:
    """The demo user signs in through the standard login route, not a special path."""
    app = demo_app()
    with new_session() as db:
        ensure_demo_user(db)

    res = TestClient(app).post(LOGIN, json=_login_body())

    assert res.status_code == 200
    assert res.json()["username"] == settings_module.settings.demo_username
    assert SESSION_COOKIE_NAME in res.cookies


def test_demo_user_role_is_user(demo_app: Callable[..., FastAPI]) -> None:
    """The demo user is a plain user, never an admin."""
    demo_app()
    with new_session() as db:
        user = ensure_demo_user(db)
        assert user.role == UserRole.USER


def test_demo_session_is_read_only_but_login_passes(
    demo_app: Callable[..., FastAPI],
) -> None:
    """Writes are blocked, yet the login POST is not caught by the middleware."""
    app = demo_app()
    with new_session() as db:
        ensure_demo_user(db)
    client = TestClient(app)

    blocked = client.post(f"{API_V1_PREFIX}/projects", json={})
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "Demo deployment is read-only"

    login = client.post(LOGIN, json=_login_body())
    assert login.status_code == 200


def test_password_rehash_self_heals(
    demo_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed demo password is re-hashed on the next seed; the old one 401s."""
    app = demo_app()
    old_password = settings_module.settings.demo_password
    with new_session() as db:
        ensure_demo_user(db)

    monkeypatch.setattr(settings_module.settings, "demo_password", "new-demo-secret")
    with new_session() as db:
        ensure_demo_user(db)

    client = TestClient(app)
    new_login = client.post(LOGIN, json=_login_body())
    assert new_login.status_code == 200

    old_login = client.post(
        LOGIN,
        json={
            "identifier": settings_module.settings.demo_username,
            "password": old_password,
        },
    )
    assert old_login.status_code == 401


def test_reseeding_unchanged_is_idempotent(
    demo_app: Callable[..., FastAPI],
) -> None:
    """Seeding twice with the same password neither errors nor breaks login."""
    app = demo_app()
    with new_session() as db:
        ensure_demo_user(db)
    with new_session() as db:
        ensure_demo_user(db)

    res = TestClient(app).post(LOGIN, json=_login_body())
    assert res.status_code == 200


def test_legacy_admin_demo_row_is_healed(demo_app: Callable[..., FastAPI]) -> None:
    """An old admin, password-less demo row is demoted to user and given a hash."""
    demo_app()
    with new_session() as db:
        db.add(
            User(
                username=settings_module.settings.demo_username,
                role=UserRole.ADMIN,
            )
        )
        db.commit()

    with new_session() as db:
        user = ensure_demo_user(db)
        assert user.role == UserRole.USER
        assert user.password_hash is not None
