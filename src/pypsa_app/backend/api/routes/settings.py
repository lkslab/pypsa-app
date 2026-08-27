"""Agent LLM settings routes, scoped to the current user.

In server mode each user has their own config; in local (single-user or no
auth) mode there is no user, so the write falls back to the global store.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.settings import (
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
)
from pypsa_app.backend.services import runtime_settings

router = APIRouter()


def _response(db: Session, user_id: UUID | None) -> AgentLLMSettingsResponse:
    config = runtime_settings.resolve_agent_llm(db, user_id)
    return AgentLLMSettingsResponse(
        models=config.models,
        # Only this scope's stored key, never the env fallback, so a server-mode
        # user is never shown the shared/global provider key.
        api_key=runtime_settings.get_value(db, runtime_settings.KEY_API_KEY, user_id),
        base_url=config.base_url,
        configured=runtime_settings.agent_llm_config(db, user_id) is not None,
    )


@router.get("/agent-llm")
def get_agent_llm_settings(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> AgentLLMSettingsResponse:
    """The resolved agent LLM settings for this user, with plaintext key for the UI."""
    return _response(db, user.id if user is not None else None)


@router.put("/agent-llm")
def update_agent_llm_settings(
    body: AgentLLMSettingsUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> AgentLLMSettingsResponse:
    """Set or clear each override. A null field clears it back to the default."""
    user_id = user.id if user is not None else None
    models = None if body.models is None else ",".join(body.models)
    runtime_settings.set_value(db, runtime_settings.KEY_MODELS, models, user_id)
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, body.api_key, user_id)
    runtime_settings.set_value(
        db, runtime_settings.KEY_BASE_URL, body.base_url, user_id
    )
    return _response(db, user_id)
