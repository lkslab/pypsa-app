"""Tests for the OIDC client adapter: discovery, PKCE flow, ID-token validation.

respx intercepts discovery, JWKS and token-endpoint HTTP so real Authlib code
runs minus the network; the flow state lives in the fake session store's
redis_client (tests/conftest.py's FakeFlowRedis), the same fake the rest of
the auth suite uses for sessions.
"""

import json
import time
from typing import Any

import httpx
import pytest
import respx
from authlib.jose import JsonWebKey, jwt

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.auth.oidc import OIDCClient, OIDCError, get_oidc_client
from tests.conftest import FakeSessionStore

ISSUER = "https://idp.example.com"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
AUTHORIZATION_ENDPOINT = f"{ISSUER}/authorize"
TOKEN_ENDPOINT = f"{ISSUER}/token"
JWKS_URI = f"{ISSUER}/jwks"
CLIENT_ID = "test-client"
CLIENT_SECRET = "test-secret"
REDIRECT_URI = "https://app.example.com/api/v1/auth/oidc/callback"
KID = "test-kid"

DISCOVERY_DOCUMENT = {
    "issuer": ISSUER,
    "authorization_endpoint": AUTHORIZATION_ENDPOINT,
    "token_endpoint": TOKEN_ENDPOINT,
    "jwks_uri": JWKS_URI,
}


@pytest.fixture(scope="module")
def rsa_key() -> Any:
    return JsonWebKey.generate_key("RSA", 2048, is_private=True)


@pytest.fixture
def jwks(rsa_key: Any) -> dict[str, Any]:
    public = rsa_key.as_dict(is_private=False)
    public["kid"] = KID
    return {"keys": [public]}


def _sign(rsa_key: Any, claims: dict[str, Any], *, kid: str = KID) -> str:
    header = {"alg": "RS256", "kid": kid}
    return jwt.encode(header, claims, rsa_key).decode("utf-8")


def _id_token_claims(**overrides: Any) -> dict[str, Any]:
    claims = {
        "iss": ISSUER,
        "sub": "user-123",
        "aud": CLIENT_ID,
        "exp": int(time.time()) + 300,
        "nonce": "placeholder",
        "email": "user@example.com",
        "preferred_username": "user1",
        "name": "User One",
    }
    claims.update(overrides)
    return claims


def _mock_discovery(**kwargs: Any) -> respx.Route:
    return respx.get(DISCOVERY_URL).mock(
        return_value=httpx.Response(200, json=DISCOVERY_DOCUMENT), **kwargs
    )


def _mock_jwks(jwks: dict[str, Any]) -> respx.Route:
    return respx.get(JWKS_URI).mock(return_value=httpx.Response(200, json=jwks))


def _mock_token(id_token: str) -> respx.Route:
    return respx.post(TOKEN_ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "at-1",
                "token_type": "Bearer",
                "id_token": id_token,
            },
        )
    )


def _start_login(
    client: OIDCClient, store: FakeSessionStore
) -> tuple[str, dict[str, Any]]:
    """Run build_login_redirect and return (state, stored flow dict)."""
    _, state = client.build_login_redirect(REDIRECT_URI, "/next")
    raw_flow = store.redis_client.get(f"oidc_state:{state}")
    assert raw_flow is not None
    return state, json.loads(raw_flow)


@pytest.fixture(autouse=True)
def _oidc_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # get_oidc_client itself is cleared by tests/conftest.py's autouse
    # _fresh_oidc_client fixture, alongside the other lru_cache accessors.
    monkeypatch.setattr(settings_module.settings, "oidc_issuer_url", ISSUER)
    monkeypatch.setattr(settings_module.settings, "oidc_client_id", CLIENT_ID)
    monkeypatch.setattr(settings_module.settings, "oidc_client_secret", CLIENT_SECRET)


def test_construction_requires_oidc_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "oidc_client_secret", None)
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
    # Discovery is cached on the instance: one fetch serves both calls.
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
    ("Invalid JSON Web Key Set"), not a JoseError - regression coverage for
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
