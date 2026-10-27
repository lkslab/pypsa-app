"""The OIDC login service, over sqlite with the fake IdP and the fake flow store."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.auth.federation import (
    EmailConflictError,
    ProvisioningDisabledError,
)
from pypsa_app.backend.auth.oidc import OIDCError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import FederatedIdentity, User, UserStatus
from pypsa_app.backend.services.accounts import oidc_login
from pypsa_app.backend.services.accounts.auth import (
    AccountDisabledError,
    AccountPendingError,
)
from tests.conftest import FakeSessionStore
from tests.helpers.oidc import (
    AUTHORIZATION_ENDPOINT,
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

SUBJECT = "user-123"
EMAIL = "user@example.com"


@pytest.fixture(scope="module")
def rsa_key() -> Any:
    return _generate_rsa_key()


@pytest.fixture
def db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    s = settings_module.settings
    monkeypatch.setattr(s, "database_url", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setattr(s, "data_dir", str(tmp_path))
    monkeypatch.setattr(s, "base_url", "http://localhost/")
    monkeypatch.setattr(s, "mode", "server")
    monkeypatch.setattr(s, "oidc_issuer_url", ISSUER)
    monkeypatch.setattr(s, "oidc_client_id", CLIENT_ID)
    monkeypatch.setattr(s, "oidc_client_secret", CLIENT_SECRET)
    run_migrations()
    with new_session() as session:
        yield session


def _seed_user(
    db: Session,
    *,
    email: str | None = EMAIL,
    status: UserStatus = UserStatus.ACTIVE,
    subject: str | None = None,
) -> UUID:
    user = User(username="alice", email=email, password_hash=None, status=status)
    db.add(user)
    db.flush()
    if subject is not None:
        db.add(FederatedIdentity(user_id=user.id, issuer=ISSUER, subject=subject))
    db.commit()
    return user.id


def _begin(next_path: str = "/projects") -> str:
    _, state = oidc_login.begin_login(next_path)
    return state


def _arm_idp(store: FakeSessionStore, state: str, rsa_key: Any, **claims: Any) -> None:
    raw = store.redis_client.get(f"oidc_state:{state}")
    assert raw is not None
    nonce = json.loads(raw)["nonce"]
    _mock_jwks(_jwks_for(rsa_key))
    _mock_token(_sign(rsa_key, _id_token_claims(nonce=nonce, **claims)))


def test_callback_redirect_uri_is_absolute_without_double_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "base_url", "https://app.example/")
    assert (
        oidc_login.callback_redirect_uri()
        == "https://app.example/api/v1/auth/oidc/callback"
    )


@respx.mock
def test_begin_login_returns_the_idp_url_and_state(
    db: Session, fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()

    url, state = oidc_login.begin_login("/projects")

    assert url.startswith(AUTHORIZATION_ENDPOINT)
    assert f"state={state}" in url
    assert fake_session_store.redis_client.get(f"oidc_state:{state}") is not None


@respx.mock
def test_begin_login_raises_oidc_error_for_an_unreachable_idp(
    db: Session, fake_session_store: FakeSessionStore
) -> None:
    respx.get(DISCOVERY_URL).mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(OIDCError) as exc:
        oidc_login.begin_login("/")

    assert exc.value.code == ErrorCode.OIDC_FAILED


@respx.mock
def test_complete_login_returns_the_linked_user_and_next_path(
    db: Session, fake_session_store: FakeSessionStore, rsa_key: Any
) -> None:
    _mock_discovery()
    user_id = _seed_user(db, subject=SUBJECT)
    state = _begin("/projects")
    _arm_idp(fake_session_store, state, rsa_key)

    user, next_path = oidc_login.complete_login(db, "auth-code", state)

    assert user.id == user_id
    assert next_path == "/projects"
    db.refresh(user)
    assert user.last_login is not None
    assert not fake_session_store._sessions


@respx.mock
@pytest.mark.parametrize(
    ("setup", "error"),
    [
        ("jit_off", ProvisioningDisabledError),
        ("conflict", EmailConflictError),
        ("pending", AccountPendingError),
        ("disabled", AccountDisabledError),
    ],
)
def test_complete_login_refuses_with_a_coded_error_and_opens_no_session(
    db: Session,
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    monkeypatch: pytest.MonkeyPatch,
    setup: str,
    error: type[Exception],
) -> None:
    _mock_discovery()
    claims: dict[str, Any] = {}
    if setup == "jit_off":
        monkeypatch.setattr(settings_module.settings, "oidc_jit_enabled", False)
    elif setup == "conflict":
        _seed_user(db)
        claims["sub"] = "someone-else"
    elif setup == "pending":
        _seed_user(db, subject=SUBJECT, status=UserStatus.PENDING)
    else:
        _seed_user(db, subject=SUBJECT, status=UserStatus.DISABLED)
    state = _begin()
    _arm_idp(fake_session_store, state, rsa_key, **claims)

    with pytest.raises(error):
        oidc_login.complete_login(db, "auth-code", state)

    assert not fake_session_store._sessions


@respx.mock
def test_complete_login_with_an_unknown_state_raises_oidc_error(
    db: Session, fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()

    with pytest.raises(OIDCError):
        oidc_login.complete_login(db, "auth-code", "never-issued")
