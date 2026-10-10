"""Scoped credentials: one signed token binding a user, a project and a turn.

The app mints one per agent turn and the agent echoes it as a Bearer token.
Public routes honor it only when they carry ``SCOPED_CREDENTIAL_ROUTE`` as their
``openapi_extra``, and then only for the credential's project; the private
back-channel routes additionally bind the turn.
"""

from typing import Any, NamedTuple
from uuid import UUID

from itsdangerous import BadSignature, URLSafeTimedSerializer
from starlette.requests import Request

from pypsa_app.backend.settings import settings

SCOPED_CREDENTIAL_ROUTE: dict[str, Any] = {"x-scoped-credential": True}
"""A route's ``openapi_extra`` opt-in to scoped credentials; unmarked routes
refuse them."""


class ScopedCredential(NamedTuple):
    user_id: UUID
    project_id: UUID
    turn_id: UUID


def _serializer() -> URLSafeTimedSerializer:
    if not settings.agent_service_secret:
        msg = "agent_service_secret is not configured"
        raise RuntimeError(msg)
    return URLSafeTimedSerializer(
        settings.agent_service_secret, salt="scoped-credential"
    )


def mint_scoped_credential(user_id: UUID, project_id: UUID, turn_id: UUID) -> str:
    return _serializer().dumps(
        {
            "user_id": str(user_id),
            "project_id": str(project_id),
            "turn_id": str(turn_id),
        }
    )


def verify_scoped_credential(token: str) -> ScopedCredential | None:
    """Return the credential, or None for anything invalid or expired."""
    if not settings.agent_service_secret:
        return None
    max_age = settings.agent_turn_timeout + 60
    try:
        data = _serializer().loads(token, max_age=max_age)
        return ScopedCredential(
            UUID(data["user_id"]), UUID(data["project_id"]), UUID(data["turn_id"])
        )
    except (BadSignature, KeyError, ValueError, TypeError):
        return None


def credential_scope(request: Request) -> UUID | None:
    """The credential's project id, or None for a cookie or auth-disabled caller."""
    credential: ScopedCredential | None = getattr(request.state, "credential", None)
    return credential.project_id if credential is not None else None
