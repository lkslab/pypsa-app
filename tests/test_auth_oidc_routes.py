"""The OIDC login/callback routes, redirect dance and JIT provisioning.

Exercised end-to-end through a TestClient, in-process HTTP against the real
routes (the bare-app pattern of tests/test_auth_routes.py), with the IdP
faked at the httpx transport via respx (tests/helpers/oidc.py) and sessions
via the fake_session_store fixture, which also backs the OIDC flow-state
store (its redis_client).
"""

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.cookies import STATE_COOKIE_NAME
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.api.routes.auth_oidc import router as oidc_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import (
    FederatedIdentity,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.conftest import FakeSessionStore
from tests.helpers.oidc import (
    CLIENT_ID,
    CLIENT_SECRET,
    DISCOVERY_URL,
    ISSUER,
)
from tests.helpers.oidc import generate_rsa_key as _generate_rsa_key
from tests.helpers.oidc import id_token_claims as _id_token_claims
from tests.helpers.oidc import jwks_for as _jwks_for
from tests.helpers.oidc import mock_discovery as _mock_discovery
from tests.helpers.oidc import mock_jwks as _mock_jwks
from tests.helpers.oidc import mock_token as _mock_token
from tests.helpers.oidc import sign as _sign

DEFAULT_SUBJECT = "user-123"
DEFAULT_EMAIL = "user@example.com"


@pytest.fixture(scope="module")
def rsa_key() -> Any:
    return _generate_rsa_key()


@pytest.fixture
def jwks(rsa_key: Any) -> dict[str, Any]:
    return _jwks_for(rsa_key)


@pytest.fixture
def build_app(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store: FakeSessionStore,
) -> Callable[..., FastAPI]:
    """A bare app carrying the real auth + OIDC routers on an isolated sqlite DB."""

    def _make(**overrides: object) -> FastAPI:
        url = f"sqlite:///{tmp_path}/test.db"
        monkeypatch.setattr(settings_module.settings, "database_url", url)
        monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
        monkeypatch.setattr(settings_module.settings, "base_url", "http://localhost")
        monkeypatch.setattr(settings_module.settings, "mode", "server")
        monkeypatch.setattr(settings_module.settings, "oidc_issuer_url", ISSUER)
        monkeypatch.setattr(settings_module.settings, "oidc_client_id", CLIENT_ID)
        monkeypatch.setattr(
            settings_module.settings, "oidc_client_secret", CLIENT_SECRET
        )
        for name, value in overrides.items():
            monkeypatch.setattr(settings_module.settings, name, value)
        run_migrations()
        monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)

        app = FastAPI()
        install_exception_handlers(app)
        app.include_router(auth_router, prefix="/auth")
        app.include_router(oidc_router, prefix="/auth/oidc")
        return app

    return _make


def _seed_user(
    username: str,
    *,
    email: str | None,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    subject: str | None = None,
) -> UUID:
    """A user, optionally pre-linked to `subject` at ISSUER via a FederatedIdentity."""
    with new_session() as s:
        user = User(
            username=username,
            email=email,
            password_hash=None,
            role=role,
            status=status,
        )
        s.add(user)
        s.flush()
        if subject is not None:
            s.add(FederatedIdentity(user_id=user.id, issuer=ISSUER, subject=subject))
        s.commit()
        s.refresh(user)
        return user.id


def _user_count() -> int:
    with new_session() as s:
        return s.scalar(select(func.count()).select_from(User)) or 0


def _get_user(user_id: UUID) -> User:
    with new_session() as s:
        user = s.get(User, user_id)
        assert user is not None
        s.expunge(user)
        return user


def _login_and_get_state(client: TestClient, *, next_path: str | None = None) -> str:
    params = {"next": next_path} if next_path is not None else {}
    res = client.get("/auth/oidc/login", params=params, follow_redirects=False)
    assert res.status_code == 307
    return res.cookies[STATE_COOKIE_NAME]


def _assert_state_cookie_cleared(res: Any) -> None:
    """The response expires the state cookie, whatever else it sets."""
    cleared = [
        h
        for h in res.headers.get_list("set-cookie")
        if h.startswith(f"{STATE_COOKIE_NAME}=") and "max-age=0" in h.lower()
    ]
    assert len(cleared) == 1, res.headers.get_list("set-cookie")


def _flow_nonce(store: FakeSessionStore, state: str) -> str:
    raw = store.redis_client.get(f"oidc_state:{state}")
    assert raw is not None
    return json.loads(raw)["nonce"]


def _complete_callback(
    client: TestClient,
    store: FakeSessionStore,
    state: str,
    rsa_key: Any,
    *,
    code: str = "auth-code",
    **claim_overrides: Any,
) -> Any:
    nonce = _flow_nonce(store, state)
    id_token = _sign(rsa_key, _id_token_claims(nonce=nonce, **claim_overrides))
    _mock_token(id_token)
    return client.get(
        f"/auth/oidc/callback?code={code}&state={state}", follow_redirects=False
    )


# --- login --------------------------------------------------------------------


@respx.mock
def test_login_redirect_carries_state_cookie_and_idp_url(
    build_app: Callable[..., FastAPI],
) -> None:
    _mock_discovery()
    app = build_app()

    res = TestClient(app).get("/auth/oidc/login", follow_redirects=False)

    assert res.status_code == 307
    assert res.headers["location"].startswith(f"{ISSUER}/authorize")
    assert STATE_COOKIE_NAME in res.cookies
    set_cookie = res.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "max-age=600" in set_cookie


@respx.mock
def test_login_with_unreachable_idp_redirects_oidc_failed(
    build_app: Callable[..., FastAPI],
) -> None:
    """build_login_redirect's OIDCError must not escape as a raw 500.

    The browser is mid-navigation here, same as at the callback, so a dead
    IdP has to land on the SPA's own error page, not a JSON error body.
    """
    respx.get(DISCOVERY_URL).mock(side_effect=httpx.ConnectError("boom"))
    app = build_app()

    res = TestClient(app).get("/auth/oidc/login", follow_redirects=False)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    assert SESSION_COOKIE_NAME not in res.cookies


# --- callback -------------------------------------------------------------------


@respx.mock
def test_full_callback_signs_in_returning_user(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    _seed_user("alice", email=DEFAULT_EMAIL, subject=DEFAULT_SUBJECT)

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in res.cookies
    _assert_state_cookie_cleared(res)

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"


@respx.mock
def test_callback_for_a_disabled_user_redirects_with_account_disabled(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    _seed_user(
        "alice",
        email=DEFAULT_EMAIL,
        status=UserStatus.DISABLED,
        subject=DEFAULT_SUBJECT,
    )

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=account_disabled"
    _assert_state_cookie_cleared(res)
    assert SESSION_COOKIE_NAME not in res.cookies


@respx.mock
def test_first_login_jit_provisions_pending_and_redirects_with_account_pending(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=account_pending"
    assert SESSION_COOKIE_NAME not in res.cookies

    with new_session() as s:
        user = s.scalar(select(User).where(User.email == DEFAULT_EMAIL))
        assert user is not None
        assert user.status == UserStatus.PENDING
        assert user.role == UserRole.MEMBER
        assert user.password_hash is None
        identity = s.scalar(
            select(FederatedIdentity).where(
                FederatedIdentity.issuer == ISSUER,
                FederatedIdentity.subject == DEFAULT_SUBJECT,
            )
        )
        assert identity is not None
        assert identity.user_id == user.id
        # JIT provisioning leaves the user with zero projects.
        owned = s.scalar(
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(
                ProjectMember.user_id == user.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        )
        assert owned is None


@respx.mock
def test_jit_disabled_redirects_provisioning_disabled(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app(oidc_jit_enabled=False)
    before = _user_count()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=provisioning_disabled"
    assert SESSION_COOKIE_NAME not in res.cookies
    assert _user_count() == before


@respx.mock
def test_email_conflict_redirects_error_email_conflict_and_creates_no_user(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    _seed_user("taken", email=DEFAULT_EMAIL, role=UserRole.MEMBER)
    before = _user_count()

    client = TestClient(app)
    state = _login_and_get_state(client)
    # A different subject asserting the same email as the existing account.
    res = _complete_callback(
        client, fake_session_store, state, rsa_key, sub="a-different-subject"
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=email_conflict"
    assert SESSION_COOKIE_NAME not in res.cookies
    assert _user_count() == before


@respx.mock
def test_initial_admin_match_provisions_admin_and_signs_in(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app(oidc_initial_admin=DEFAULT_SUBJECT)

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in res.cookies

    with new_session() as s:
        user = s.scalar(select(User).where(User.email == DEFAULT_EMAIL))
        assert user is not None
        assert user.role == UserRole.ADMIN


@respx.mock
def test_state_mismatch_rejected(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
) -> None:
    _mock_discovery()
    app = build_app()
    before = _user_count()

    client = TestClient(app)
    _login_and_get_state(client)

    res = client.get(
        "/auth/oidc/callback?code=auth-code&state=not-the-real-state",
        follow_redirects=False,
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    assert SESSION_COOKIE_NAME not in res.cookies
    assert _user_count() == before
    _assert_state_cookie_cleared(res)


@respx.mock
def test_idp_error_param_redirects_error_oidc_failed_and_clears_state(
    build_app: Callable[..., FastAPI],
) -> None:
    _mock_discovery()
    app = build_app()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = client.get(
        f"/auth/oidc/callback?error=access_denied&state={state}",
        follow_redirects=False,
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    _assert_state_cookie_cleared(res)


@respx.mock
@pytest.mark.parametrize(
    "unsafe_next",
    [
        "https://evil.example/steal",
        "//evil.example/steal",
        "/\\evil.example/steal",
    ],
    ids=["absolute", "protocol-relative", "backslash"],
)
def test_absolute_next_url_is_ignored(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
    unsafe_next: str,
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    _seed_user(
        "alice", email=DEFAULT_EMAIL, role=UserRole.MEMBER, subject=DEFAULT_SUBJECT
    )

    client = TestClient(app)
    state = _login_and_get_state(client, next_path=unsafe_next)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/"


@respx.mock
def test_identity_keyed_on_issuer_subject_survives_changed_email(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    user_id = _seed_user(
        "alice",
        email="original@example.com",
        role=UserRole.MEMBER,
        subject=DEFAULT_SUBJECT,
    )

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(
        client, fake_session_store, state, rsa_key, email="changed@example.com"
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in res.cookies

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"

    stored = _get_user(user_id)
    assert stored.email == "original@example.com"
