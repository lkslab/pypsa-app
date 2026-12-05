"""Tests for the OIDC client adapter, discovery, PKCE flow, ID-token validation.

respx intercepts discovery, JWKS and token-endpoint HTTP so real Authlib code
runs minus the network. The flow state lives in the fake session store's
redis_client, the `redis_client` fixture: a real server when that leg is on.
"""

import json
import time
from typing import Any

import httpx
import pytest
import respx

from pypsa_app.backend.auth.oidc import OIDCClient, OIDCError, get_oidc_client
from tests.support.fakes.redis import FakeRedis
from tests.support.fakes.session_store import FakeSessionStore
from tests.support.oidc import (
    CLIENT_ID,
    CLIENT_SECRET,
    DISCOVERY_URL,
    ISSUER,
    TOKEN_ENDPOINT,
)
from tests.support.oidc import generate_rsa_key as _generate_rsa_key
from tests.support.oidc import id_token_claims as _id_token_claims
from tests.support.oidc import jwks_for as _jwks_for
from tests.support.oidc import mock_discovery as _mock_discovery
from tests.support.oidc import mock_jwks as _mock_jwks
from tests.support.oidc import mock_token as _mock_token
from tests.support.oidc import sign as _sign
from tests.support.settings import settings_override

REDIRECT_URI = "https://app.example.com/api/v1/auth/oidc/callback"


@pytest.fixture(scope="module")
def rsa_key() -> Any:
    return _generate_rsa_key()


@pytest.fixture
def jwks(rsa_key: Any) -> dict[str, Any]:
    return _jwks_for(rsa_key)


def _start_login(
    client: OIDCClient, store: FakeSessionStore
) -> tuple[str, dict[str, Any]]:
    """Run build_login_redirect and return (state, stored flow dict)."""
    _, state = client.build_login_redirect(REDIRECT_URI, "/next")
    raw_flow = store.redis_client.get(f"oidc_state:{state}")
    assert raw_flow is not None
    return state, json.loads(raw_flow)


@pytest.fixture(autouse=True)
def _oidc_settings() -> None:
    # get_oidc_client itself is cleared by tests/conftest.py's autouse
    # _process_state fixture, alongside the other holders.
    settings_override(
        mode="server",
        oidc_issuer_url=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret=CLIENT_SECRET,
    )


def test_construction_requires_oidc_enabled() -> None:
    settings_override(
        mode="server",
        oidc_issuer_url=None,
        oidc_client_id=None,
        oidc_client_secret=None,
    )
    with pytest.raises(RuntimeError):
        OIDCClient()


@respx.mock
def test_happy_path_yields_identity(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    discovery_route = _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(rsa_key, _id_token_claims(nonce=flow["nonce"]))
    _mock_token(id_token)

    identity, next_path = client.complete_login(
        code="auth-code", state=state, redirect_uri=REDIRECT_URI
    )

    assert identity.issuer == ISSUER
    assert identity.subject == "user-123"
    assert identity.email == "user@example.com"
    assert identity.preferred_username == "user1"
    assert identity.name == "User One"
    assert next_path == "/next"
    # Discovery is cached on the instance, one fetch serves both calls.
    assert discovery_route.call_count == 1


@respx.mock
def test_wrong_nonce_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, _flow = _start_login(client, fake_session_store)

    id_token = _sign(rsa_key, _id_token_claims(nonce="not-the-real-nonce"))
    _mock_token(id_token)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_wrong_audience_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(
        rsa_key, _id_token_claims(nonce=flow["nonce"], aud="someone-elses-client")
    )
    _mock_token(id_token)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_expired_token_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(
        rsa_key,
        _id_token_claims(nonce=flow["nonce"], exp=int(time.time()) - 100),
    )
    _mock_token(id_token)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_tampered_signature_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(rsa_key, _id_token_claims(nonce=flow["nonce"]))
    header, payload, signature = id_token.split(".")
    tampered_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    tampered_token = f"{header}.{payload}.{tampered_signature}"
    _mock_token(tampered_token)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_unknown_kid_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    """A kid absent from the JWKS (key-rotation race, or an alg-confusion probe).

    authlib's joserfc-backed jwt.decode raises a plain ValueError here
    ("Invalid JSON Web Key Set"), not a JoseError, regression coverage for
    that split.
    """
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(rsa_key, _id_token_claims(nonce=flow["nonce"]), kid="unknown-kid")
    _mock_token(id_token)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_replayed_state_rejected(
    rsa_key: Any, jwks: dict[str, Any], fake_session_store: FakeSessionStore
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)

    client = get_oidc_client()
    state, flow = _start_login(client, fake_session_store)

    id_token = _sign(rsa_key, _id_token_claims(nonce=flow["nonce"]))
    _mock_token(id_token)

    client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_expired_state_rejected(fake_session_store: FakeSessionStore) -> None:
    _mock_discovery()

    client = get_oidc_client()
    fake_session_store.redis_client = FakeRedis()  # `expire_now` is fake-only
    state, _flow = _start_login(client, fake_session_store)
    fake_session_store.redis_client.expire_now(f"oidc_state:{state}")

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)


@respx.mock
def test_discovery_network_error_raises_oidc_error(
    fake_session_store: FakeSessionStore,
) -> None:
    respx.get(DISCOVERY_URL).mock(side_effect=httpx.ConnectError("boom"))

    client = get_oidc_client()
    with pytest.raises(OIDCError):
        client.build_login_redirect(REDIRECT_URI, "/next")


@respx.mock
def test_token_endpoint_network_error_raises_oidc_error(
    fake_session_store: FakeSessionStore,
) -> None:
    _mock_discovery()
    respx.post(TOKEN_ENDPOINT).mock(side_effect=httpx.ConnectError("boom"))

    client = get_oidc_client()
    state, _flow = _start_login(client, fake_session_store)

    with pytest.raises(OIDCError):
        client.complete_login(code="auth-code", state=state, redirect_uri=REDIRECT_URI)
