"""The public auth API: setup, register, login, logout, me, password change.

Exercised end-to-end through a TestClient so the session cookie set on one
response actually authenticates the next request, using the in-memory
fake_session_store standing in for Redis.
"""

from collections.abc import Callable
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.auth.password_login import (
    password_login_enabled,
    set_password_login_override,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.permissions import permission_names_for_role
from pypsa_app.backend.ratelimit import build_rate_limiter
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import API_V1_PREFIX, SESSION_COOKIE_NAME, Settings

GOOD_PASSWORD = "correct-horse"


@pytest.fixture
def build_app(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> Callable[..., FastAPI]:
    """Build a FastAPI app on an isolated sqlite DB with the real auth flow.

    Unlike app_factory it neither seeds a user nor overrides identity, so the
    session cookie is what actually authenticates. The bare app carries no
    rate_limiter state, so the routes' rate-limit dependencies no-op.
    """

    def _make(**overrides: object) -> FastAPI:
        url = f"sqlite:///{tmp_path}/test.db"
        monkeypatch.setattr(settings_module.settings, "database_url", url)
        monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
        monkeypatch.setattr(settings_module.settings, "base_url", "http://localhost")
        monkeypatch.setattr(settings_module.settings, "mode", "server")
        for name, value in overrides.items():
            monkeypatch.setattr(settings_module.settings, name, value)
        run_migrations()
        monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)

        app = FastAPI()
        install_exception_handlers(app)
        app.include_router(auth_router, prefix="/auth")
        app.include_router(version_router, prefix="/version")
        return app

    return _make


def _seed_user(
    username: str,
    *,
    password: str | None = GOOD_PASSWORD,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    email: str | None = None,
) -> UUID:
    with new_session() as s:
        user = User(
            username=username,
            email=email,
            password_hash=hash_password(password) if password else None,
            role=role,
            status=status,
        )
        s.add(user)
        s.commit()
        s.refresh(user)
        return user.id


# --- setup ------------------------------------------------------------------


def test_setup_creates_the_first_admin_when_empty(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    body = res.json()
    assert body["username"] == "root"
    assert body["email"] == "root@example.com"
    assert body["role"] == "admin"
    assert "password_hash" not in body


def test_setup_conflicts_once_a_user_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("someone")

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


def test_setup_ignores_the_passwordless_system_user(
    build_app: Callable[..., FastAPI],
) -> None:
    """A DB that once ran local mode must still reach first-run setup."""
    app = build_app()
    _seed_user("system", password=None, role=UserRole.ADMIN)

    with TestClient(app) as client:
        version = client.get("/version/")
        assert version.json()["auth"]["setup_required"] is True

        res = client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

    assert res.status_code == 201
    assert res.json()["role"] == "admin"


def test_setup_cookie_authenticates_me(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    with TestClient(app) as client:
        setup = client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )
        assert setup.status_code == 201
        assert SESSION_COOKIE_NAME in setup.cookies

        me = client.get("/auth/me")

    assert me.status_code == 200
    assert me.json()["username"] == "root"


def test_me_carries_the_permissions_of_the_role(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    with TestClient(app) as client:
        client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

        me = client.get("/auth/me")

    assert me.json()["permissions"] == permission_names_for_role(UserRole.ADMIN)
    assert me.json()["permissions"]


def test_setup_too_short_password_is_422(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).post(
        "/auth/setup",
        json={"username": "root", "email": "root@example.com", "password": "short"},
    )

    assert res.status_code == 422


# --- register ---------------------------------------------------------------


def test_register_is_403_when_disabled(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(auth_registration_enabled=False)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403


def test_register_creates_a_pending_user_when_approval_is_on(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(auth_registration_enabled=True, auth_registration_approval=True)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json()["status"] == "pending"
    # No session cookie: a pending account cannot sign in.
    assert SESSION_COOKIE_NAME not in res.cookies


def test_register_creates_an_active_user_when_approval_is_off(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(auth_registration_enabled=True, auth_registration_approval=False)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json()["status"] == "active"


def test_login_tier_429s_before_password_verification(
    build_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sixth login attempt is a 429 while the first five are 401s."""
    monkeypatch.setattr(settings_module.settings, "ratelimit_login", "5/minute")
    app = build_app()
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=MemoryStorage()
    )
    _seed_user("victim")

    client = TestClient(app)
    body = {"identifier": "victim", "password": "wrong-password"}
    codes = [client.post("/auth/login", json=body).status_code for _ in range(6)]

    assert codes == [401] * 5 + [429], codes


def test_register_duplicate_username_is_409(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(auth_registration_enabled=True)
    _seed_user("taken", email="taken@example.com")

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "taken",
            "email": "other@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


def test_register_duplicate_email_is_409(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(auth_registration_enabled=True)
    _seed_user("taken", email="dup@example.com")

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "fresh",
            "email": "dup@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


def test_register_notifies_admins_with_string_emails(
    build_app: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pending-signup notification carries only real admin emails, no None."""
    app = build_app(auth_registration_enabled=True)
    _seed_user("boss", role=UserRole.ADMIN, email="boss@example.com")
    _seed_user("mute-admin", role=UserRole.ADMIN, email=None)

    calls: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.auth.send_new_user_pending_email",
        lambda emails, username: calls.append((emails, username)),
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert len(calls) == 1
    emails, username = calls[0]
    assert emails == ["boss@example.com"]
    assert None not in emails
    assert username == "newbie"


def test_register_without_admins_sends_no_notification(
    build_app: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = build_app(auth_registration_enabled=True)

    calls: list[object] = []
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.auth.send_new_user_pending_email",
        lambda *args: calls.append(args),
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert calls == []


# --- login ------------------------------------------------------------------


def test_login_by_username(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 200
    assert res.json()["username"] == "alice"
    assert SESSION_COOKIE_NAME in res.cookies


def test_login_sets_a_session_cookie_without_max_age(
    build_app: Callable[..., FastAPI],
) -> None:
    """No Max-Age/Expires: it is a session cookie, Redis TTL is the authority."""
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 200
    set_cookie = res.headers["set-cookie"].lower()
    assert SESSION_COOKIE_NAME.lower() in set_cookie
    assert "max-age" not in set_cookie
    assert "expires" not in set_cookie


def test_login_by_email(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    res = TestClient(app).post(
        "/auth/login",
        json={"identifier": "alice@example.com", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 200
    assert res.json()["username"] == "alice"


def test_wrong_password_and_missing_user_are_identical_401(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")
    client = TestClient(app)

    wrong_pw = client.post(
        "/auth/login", json={"identifier": "alice", "password": "not-the-one"}
    )
    missing = client.post(
        "/auth/login", json={"identifier": "ghost", "password": GOOD_PASSWORD}
    )

    assert wrong_pw.status_code == 401
    assert missing.status_code == 401
    # Same body shape and content, so a probe cannot tell the two apart.
    assert wrong_pw.json() == missing.json()


def test_pending_user_with_correct_creds_is_403_pending(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("waiter", status=UserStatus.PENDING, email="w@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "waiter", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403
    assert res.json() == {
        "detail": "Your account is pending approval",
        "code": "account_pending",
    }


def test_pending_user_with_wrong_creds_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Wrong credentials never reveal that the account is merely pending."""
    app = build_app()
    _seed_user("waiter", status=UserStatus.PENDING, email="w@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "waiter", "password": "nope"}
    )

    assert res.status_code == 401


def test_disabled_user_with_correct_creds_is_403_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("outcast", status=UserStatus.DISABLED, email="o@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "outcast", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403
    assert res.json() == {
        "detail": "Your account is disabled",
        "code": "account_disabled",
    }


def test_disabled_user_with_wrong_creds_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Wrong credentials never reveal that the account is disabled."""
    app = build_app()
    _seed_user("outcast", status=UserStatus.DISABLED, email="o@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "outcast", "password": "nope"}
    )

    assert res.status_code == 401


# --- logout -----------------------------------------------------------------


def test_logout_clears_the_session(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert client.get("/auth/me").status_code == 200

        logout = client.post("/auth/logout")
        assert logout.status_code == 204

        assert client.get("/auth/me").status_code == 401


def test_get_logout_is_405(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/logout")

    assert res.status_code == 405


# --- me ---------------------------------------------------------------------


def test_me_without_a_session_is_401(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/me")

    assert res.status_code == 401


def test_me_without_a_session_says_authentication_required(
    build_app: Callable[..., FastAPI],
) -> None:
    res = TestClient(build_app()).get("/auth/me")

    assert res.json() == {"detail": "Authentication required"}


def test_me_for_a_session_whose_user_was_disabled_since_is_403(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    user_id = _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        with new_session() as s:
            s.get(User, user_id).status = UserStatus.DISABLED
            s.commit()

        res = client.get("/auth/me")

    assert res.status_code == 403
    assert res.json()["code"] == "account_disabled"


def test_me_with_only_a_bearer_header_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Machine auth is gone, so a Bearer header alone resolves to anonymous."""
    app = build_app()

    res = TestClient(app).get(
        "/auth/me", headers={"Authorization": "Bearer some-random-token"}
    )

    assert res.status_code == 401


def test_a_bearer_header_does_not_displace_the_session_cookie(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    with TestClient(app) as client:
        client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

        res = client.get("/auth/me", headers={"Authorization": "Bearer junk"})

    assert res.status_code == 200
    assert res.json()["username"] == "root"


# --- password change --------------------------------------------------------


def test_password_change_happy_path(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")
    new_password = "brand-new-secret"

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        changed = client.put(
            "/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": new_password},
        )
        assert changed.status_code == 204
        client.post("/auth/logout")

        old = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert old.status_code == 401
        new = client.post(
            "/auth/login", json={"identifier": "alice", "password": new_password}
        )
        assert new.status_code == 200


def test_password_change_keeps_current_session_revokes_others(
    build_app: Callable[..., FastAPI],
    fake_session_store,
) -> None:
    """The caller's own session survives; every other session for them stops."""
    app = build_app()
    user_id = _seed_user("alice", email="alice@example.com")
    other_session = fake_session_store.create_session(user_id)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert client.get("/auth/me").status_code == 200

        changed = client.put(
            "/auth/password",
            json={
                "current_password": GOOD_PASSWORD,
                "new_password": "brand-new-secret",
            },
        )
        assert changed.status_code == 204

        # The session that made the change is still valid.
        assert client.get("/auth/me").status_code == 200

    # A different session for the same user was revoked.
    assert fake_session_store.get_user_id(other_session) is None


def test_password_change_wrong_current_is_403(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        res = client.put(
            "/auth/password",
            json={"current_password": "wrong", "new_password": "brand-new-secret"},
        )

    assert res.status_code == 403


def test_password_change_too_short_new_is_422(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        res = client.put(
            "/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": "short"},
        )

    assert res.status_code == 422


def test_password_change_unauthenticated_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).put(
        "/auth/password",
        json={"current_password": GOOD_PASSWORD, "new_password": "brand-new-secret"},
    )

    assert res.status_code == 401


# --- /version.auth capabilities ---------------------------------------------


def test_version_auth_disabled_is_all_false(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(mode="local")

    res = TestClient(app).get("/version/")

    assert res.status_code == 200
    auth = res.json()["auth"]
    assert auth == {
        "enabled": False,
        "registration_enabled": False,
        "registration_approval": False,
        "setup_required": False,
        "password_login_enabled": True,
        "oidc_enabled": False,
        "oidc_provider_name": None,
    }


def test_version_setup_required_when_enabled_and_empty(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(mode="server", auth_registration_enabled=True)

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["enabled"] is True
    assert auth["registration_enabled"] is True
    assert auth["setup_required"] is True


def test_version_setup_not_required_once_a_user_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(mode="server")
    _seed_user("alice", email="alice@example.com")

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["enabled"] is True
    assert auth["setup_required"] is False


def test_version_reports_registration_approval(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        mode="server", auth_registration_enabled=True, auth_registration_approval=True
    )

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["registration_approval"] is True


def test_version_reports_no_registration_approval_when_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        mode="server", auth_registration_enabled=True, auth_registration_approval=False
    )

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["registration_approval"] is False


def test_version_advertises_oidc_when_configured(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        oidc_issuer_url="https://issuer.example",
        oidc_client_id="client",
        oidc_client_secret="secret",
        oidc_provider_name="Acme SSO",
    )

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["oidc_enabled"] is True
    assert auth["oidc_provider_name"] == "Acme SSO"


def test_version_oidc_provider_name_is_none_when_oidc_off(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["oidc_enabled"] is False
    assert auth["oidc_provider_name"] is None


def test_password_login_disabled_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(oidc_only=True)

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["password_login_enabled"] is False


def test_set_password_login_override_writes_and_deletes_the_row(
    build_app: Callable[..., FastAPI],
) -> None:
    build_app(oidc_only=True)
    key = runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE
    with new_session() as db:
        assert password_login_enabled(db) is False

        set_password_login_override(db, enabled=True)
        assert runtime_settings.get_value(db, key) == "true"
        assert password_login_enabled(db) is True

        set_password_login_override(db, enabled=False)
        assert runtime_settings.get_value(db, key) is None
        assert password_login_enabled(db) is False


def test_password_login_enabled_ignores_override_without_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    build_app(oidc_only=False)
    with new_session() as db:
        assert password_login_enabled(db) is True
        set_password_login_override(db, enabled=False)
        assert password_login_enabled(db) is True


def test_password_login_override_reenables_it(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(oidc_only=True)
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, "true"
        )

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["password_login_enabled"] is True


def test_setup_not_required_under_oidc_only_with_no_users(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(oidc_only=True)

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["password_login_enabled"] is False
    assert auth["setup_required"] is False


def test_setup_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(oidc_only=True)

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "Password login is disabled"


def test_register_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(oidc_only=True, auth_registration_enabled=True)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403


def test_login_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(oidc_only=True)
    _seed_user("alice", email="alice@example.com")

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403


def test_password_change_403s_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    """Password login enabled at login time, then turned off before the change."""
    app = build_app(oidc_only=True)
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, "true"
        )
    _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        with new_session() as db:
            runtime_settings.set_value(
                db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, None
            )
        res = client.put(
            "/auth/password",
            json={
                "current_password": GOOD_PASSWORD,
                "new_password": "brand-new-secret",
            },
        )

    assert res.status_code == 403


def test_override_reenables_the_password_routes(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(oidc_only=True)
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, "true"
        )

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201


def test_logout_and_me_untouched_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    """Logout and /me stay reachable even though password login is off."""
    app = build_app(oidc_only=True)
    with new_session() as db:
        runtime_settings.set_value(
            db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, "true"
        )
    _seed_user("alice", email="alice@example.com")

    with TestClient(app) as client:
        login = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert login.status_code == 200

        with new_session() as db:
            runtime_settings.set_value(
                db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, None
            )

        assert client.get("/auth/me").status_code == 200
        assert client.post("/auth/logout").status_code == 204
        assert client.get("/auth/me").status_code == 401


def test_admin_bot_management_route_is_gone(
    build_app: Callable[..., FastAPI],
    fake_session_store,
) -> None:
    """Machine auth is gone, so no admin routes for it exist to reach."""
    app = build_app()
    app.include_router(admin_router, prefix="/admin")
    admin_id = _seed_user("admin", role=UserRole.ADMIN, email="admin@example.com")
    session_id = fake_session_store.create_session(admin_id)

    res = TestClient(app, cookies={SESSION_COOKIE_NAME: session_id}).get(
        "/admin/service-accounts"
    )

    assert res.status_code == 404


# --- router mounting (main.py wiring) ---------------------------------------


def _paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


def test_auth_router_is_absent_when_auth_disabled() -> None:
    app = create_app(Settings())

    assert not any(p.startswith(f"{API_V1_PREFIX}/auth/setup") for p in _paths(app))
