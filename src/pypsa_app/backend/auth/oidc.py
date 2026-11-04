"""OIDC client adapter for discovery, PKCE code flow, and ID-token validation.

Per-login flow state (state, nonce, PKCE verifier, next path) lives in Redis
under `oidc_state:{state}` for `_STATE_TTL` seconds, consumed once by
`complete_login`. Discovery metadata is cached for `_DISCOVERY_TTL` seconds
and issuer-validated, so a compromised or misconfigured discovery document is
refused rather than trusted. Every failure surfaces as `OIDCError` with a
client-safe message, no URLs or token material.
"""

import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, cast

import httpx
from authlib.common.security import generate_token
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.httpx_client import OAuth2Client
from authlib.jose import JoseError, jwt

from pypsa_app.backend.auth.session import get_session_store
from pypsa_app.backend.errors import ErrorCode, UnprocessableError
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_DISCOVERY_TTL = 300
_STATE_TTL = 600
_STATE_KEY_PREFIX = "oidc_state"
_SCOPE = "openid email profile"
_HTTP_TIMEOUT = 10.0

# Client-safe messages only, no URLs or token/claim material.
_MSG_UNREACHABLE = "Could not reach the identity provider. Please try again."
_MSG_BAD_DISCOVERY = "The identity provider is not configured correctly."
_MSG_BAD_STATE = "The login attempt has expired or was already used. Please try again."
_MSG_SIGNIN_FAILED = "Sign-in with the identity provider failed. Please try again."
_MSG_BAD_IDENTITY = "The identity provider's response could not be verified."


@dataclass(frozen=True)
class OIDCIdentity:
    """Claims mapped from a validated ID token, identity keyed on (issuer, subject)."""

    issuer: str
    subject: str
    email: str | None
    preferred_username: str | None
    name: str | None


class OIDCError(UnprocessableError):
    """A client-safe OIDC login failure. One message, no URLs or token material."""

    code = ErrorCode.OIDC_FAILED


class OIDCClient:
    """Discovery + PKCE authorization-code flow + ID-token validation."""

    def __init__(self) -> None:
        if not settings.oidc_enabled:
            msg = "OIDC is not configured"
            raise RuntimeError(msg)

        # oidc_enabled guarantees these are set, cast so callers below don't.
        self._issuer = cast("str", settings.oidc_issuer_url).rstrip("/")
        self._client_id = cast("str", settings.oidc_client_id)
        self._client_secret = cast("str", settings.oidc_client_secret)

        self._discovery: dict[str, Any] | None = None
        self._discovery_fetched_at: float = 0.0

    def _metadata(self) -> dict[str, Any]:
        """Discovery metadata, cached on the instance for `_DISCOVERY_TTL` seconds."""
        now = time.monotonic()
        if (
            self._discovery is not None
            and (now - self._discovery_fetched_at) < _DISCOVERY_TTL
        ):
            return self._discovery

        url = f"{self._issuer}/.well-known/openid-configuration"
        metadata = self._get_json(url)

        # OIDC discovery section 4.3 requires the issuer to match ours, or a
        # compromised or misconfigured endpoint could redirect trust to
        # another provider.
        if metadata.get("issuer") != self._issuer:
            logger.warning("OIDC discovery document issuer mismatch")
            raise OIDCError(_MSG_BAD_DISCOVERY)

        self._discovery = metadata
        self._discovery_fetched_at = now
        return metadata

    def _get_json(self, url: str) -> dict[str, Any]:
        """GET a JSON document, mapping every network/parse failure to OIDCError."""
        try:
            response = httpx.get(url, timeout=_HTTP_TIMEOUT)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            logger.warning("OIDC provider request failed", exc_info=True)
            raise OIDCError(_MSG_UNREACHABLE) from exc
        except ValueError as exc:
            logger.warning("OIDC provider returned invalid JSON", exc_info=True)
            raise OIDCError(_MSG_BAD_DISCOVERY) from exc

        if not isinstance(data, dict):
            raise OIDCError(_MSG_BAD_DISCOVERY)
        return data

    def build_login_redirect(
        self, redirect_uri: str, next_path: str
    ) -> tuple[str, str]:
        """Start a login, returning (authorization_url, state).

        Stores {nonce, code_verifier, next_path} in Redis under
        `oidc_state:{state}` for `_STATE_TTL` seconds.
        """
        metadata = self._metadata()
        authorization_endpoint = metadata.get("authorization_endpoint")
        if not isinstance(authorization_endpoint, str):
            raise OIDCError(_MSG_BAD_DISCOVERY)

        nonce = secrets.token_urlsafe(24)
        code_verifier = generate_token(64)

        with OAuth2Client(
            client_id=self._client_id,
            redirect_uri=redirect_uri,
            scope=_SCOPE,
            code_challenge_method="S256",
        ) as client:
            authorization_url, state = client.create_authorization_url(
                authorization_endpoint, code_verifier=code_verifier, nonce=nonce
            )

        flow_state = json.dumps(
            {"nonce": nonce, "code_verifier": code_verifier, "next_path": next_path}
        )
        redis_client = get_session_store().redis_client
        redis_client.setex(f"{_STATE_KEY_PREFIX}:{state}", _STATE_TTL, flow_state)

        return authorization_url, state

    def _consume_state(self, state: str) -> dict[str, Any]:
        """Pop and return the flow state for `state`, exactly once.

        Missing state (never issued, already consumed, or expired) raises
        OIDCError, since Redis can't distinguish the three cases.
        """
        redis_client = get_session_store().redis_client
        raw_flow = redis_client.getdel(f"{_STATE_KEY_PREFIX}:{state}")
        if raw_flow is None:
            raise OIDCError(_MSG_BAD_STATE)
        try:
            flow = json.loads(raw_flow)
        except ValueError as exc:
            logger.warning("OIDC flow state was not valid JSON", exc_info=True)
            raise OIDCError(_MSG_BAD_STATE) from exc
        if not isinstance(flow, dict):
            raise OIDCError(_MSG_BAD_STATE)
        return flow

    def complete_login(
        self, code: str, state: str, redirect_uri: str
    ) -> tuple[OIDCIdentity, str]:
        """Finish a login, returning (identity, next_path)."""
        flow = self._consume_state(state)
        metadata = self._metadata()

        token_endpoint = metadata.get("token_endpoint")
        if not isinstance(token_endpoint, str):
            raise OIDCError(_MSG_BAD_DISCOVERY)

        with OAuth2Client(
            client_id=self._client_id,
            client_secret=self._client_secret,
            redirect_uri=redirect_uri,
        ) as client:
            try:
                token = client.fetch_token(
                    token_endpoint,
                    grant_type="authorization_code",
                    code=code,
                    code_verifier=flow["code_verifier"],
                )
            except (httpx.HTTPError, OAuthError, ValueError) as exc:
                # ValueError covers a 200 response with a non-JSON body
                # (json.JSONDecodeError is a ValueError subclass).
                logger.warning("OIDC token exchange failed", exc_info=True)
                raise OIDCError(_MSG_SIGNIN_FAILED) from exc

        id_token = token.get("id_token")
        if not id_token:
            raise OIDCError(_MSG_BAD_IDENTITY)

        jwks = self._get_json(cast("str", metadata.get("jwks_uri", "")))
        identity = self._validate_id_token(
            id_token, expected_nonce=flow["nonce"], jwks=jwks
        )

        return identity, cast("str", flow.get("next_path", "/"))

    def _validate_id_token(
        self, id_token: str, *, expected_nonce: str, jwks: dict[str, Any]
    ) -> OIDCIdentity:
        """Signature, iss, aud, exp and nonce, all via authlib.jose."""
        claims_options = {
            "iss": {"essential": True, "value": self._issuer},
            "aud": {"essential": True, "value": self._client_id},
            "exp": {"essential": True},
            "nonce": {"essential": True, "value": expected_nonce},
        }
        try:
            claims = jwt.decode(id_token, jwks, claims_options=claims_options)
            claims.validate()
        except (JoseError, ValueError) as exc:
            # ValueError also covers authlib's key lookup, e.g. an unknown
            # kid from key rotation or an alg/key-type mismatch, not just
            # JoseError.
            logger.warning("OIDC ID token failed validation", exc_info=True)
            raise OIDCError(_MSG_BAD_IDENTITY) from exc

        subject = claims.get("sub")
        if not subject:
            raise OIDCError(_MSG_BAD_IDENTITY)

        return OIDCIdentity(
            issuer=self._issuer,
            subject=subject,
            email=claims.get("email"),
            preferred_username=claims.get("preferred_username"),
            name=claims.get("name"),
        )


client: Holder[OIDCClient] = Holder(OIDCClient)


def get_oidc_client() -> OIDCClient:
    """The process's OIDC client, built lazily on first use.

    Raises RuntimeError when OIDC is not configured, since callers only reach
    this when oidc_enabled is true.
    """
    return client.current()
