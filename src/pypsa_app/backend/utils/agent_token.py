"""Short lived signed tokens for the agent back-channel.

The app mints one per turn. The agent service echoes it on API calls, which
authorizes those calls as the turn's user without a stored credential.
"""

import uuid
from typing import NamedTuple

from itsdangerous import BadSignature, URLSafeTimedSerializer

from pypsa_app.backend.settings import settings


class TurnTokenData(NamedTuple):
    user_id: uuid.UUID
    turn_id: uuid.UUID


def _serializer() -> URLSafeTimedSerializer:
    if not settings.agent_service_secret:
        msg = "agent_service_secret is not configured"
        raise RuntimeError(msg)
    return URLSafeTimedSerializer(settings.agent_service_secret, salt="agent-turn")


def mint_turn_token(user_id: uuid.UUID, turn_id: uuid.UUID) -> str:
    return _serializer().dumps({"user_id": str(user_id), "turn_id": str(turn_id)})


def verify_turn_token(token: str) -> TurnTokenData | None:
    """Return the token payload, or None for anything invalid or expired."""
    max_age = settings.agent_turn_timeout + 60
    try:
        data = _serializer().loads(token, max_age=max_age)
        return TurnTokenData(uuid.UUID(data["user_id"]), uuid.UUID(data["turn_id"]))
    except (BadSignature, KeyError, ValueError, TypeError):
        return None
