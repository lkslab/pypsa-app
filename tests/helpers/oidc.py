"""Shared fake-IdP helpers, signing and respx mocks for the OIDC test suites.

Used by tests/backend/auth/test_oidc_client.py (the adapter's own unit
tests) and tests/backend/api/routes/test_auth_oidc_routes.py (the login/callback
routes, in-process), so
both fake the same identity provider shape, one discovery document, one
JWKS, one signing key, rather than keeping two copies in sync by hand.
"""

import time
from typing import Any

import httpx
import respx
from authlib.jose import JsonWebKey, jwt

ISSUER = "https://idp.example.com"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
AUTHORIZATION_ENDPOINT = f"{ISSUER}/authorize"
TOKEN_ENDPOINT = f"{ISSUER}/token"
JWKS_URI = f"{ISSUER}/jwks"
CLIENT_ID = "test-client"
CLIENT_SECRET = "test-secret"
KID = "test-kid"

DISCOVERY_DOCUMENT = {
    "issuer": ISSUER,
    "authorization_endpoint": AUTHORIZATION_ENDPOINT,
    "token_endpoint": TOKEN_ENDPOINT,
    "jwks_uri": JWKS_URI,
}


def generate_rsa_key() -> Any:
    """A fresh RSA keypair the fake IdP signs ID tokens with."""
    return JsonWebKey.generate_key("RSA", 2048, is_private=True)


def jwks_for(rsa_key: Any) -> dict[str, Any]:
    """The public JWKS document exposing `rsa_key` under `KID`."""
    public = rsa_key.as_dict(is_private=False)
    public["kid"] = KID
    return {"keys": [public]}


def sign(rsa_key: Any, claims: dict[str, Any], *, kid: str = KID) -> str:
    header = {"alg": "RS256", "kid": kid}
    return jwt.encode(header, claims, rsa_key).decode("utf-8")


def id_token_claims(**overrides: Any) -> dict[str, Any]:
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


def mock_discovery(**kwargs: Any) -> respx.Route:
    return respx.get(DISCOVERY_URL).mock(
        return_value=httpx.Response(200, json=DISCOVERY_DOCUMENT), **kwargs
    )


def mock_jwks(jwks: dict[str, Any]) -> respx.Route:
    return respx.get(JWKS_URI).mock(return_value=httpx.Response(200, json=jwks))


def mock_token(id_token: str) -> respx.Route:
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
