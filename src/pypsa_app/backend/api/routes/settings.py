"""The instance-wide assistant connection and its curated model catalogue.

Every route requires SYSTEM_MANAGE. Mounted under /api/v1/settings/ rather
than the admin router, so local mode reaches it through its synthetic admin
while the admin router itself stays server-only.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.settings import (
    AgentConnectionTestRequest,
    AgentConnectionTestResult,
    AgentDecisionTestRequest,
    AgentDecisionTestResult,
    AgentLLMSaveResponse,
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
    AgentModelsResponse,
    AgentModelUpdate,
)
from pypsa_app.backend.services import settings as settings_service

router = APIRouter()


@router.get("/agent-llm")
def get_agent_llm_settings(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentLLMSettingsResponse:
    """The resolved connections. Never returns a key, only whether one is set."""
    return settings_service.llm_settings(db)


@router.put("/agent-llm")
def update_agent_llm_settings(
    body: AgentLLMSettingsUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentLLMSaveResponse:
    """Set or clear each override. A null field clears it back to env.
    The decision model has no env default; clearing it unsets it.

    A base URL change drops every curated model, since the enabled set only
    ever describes one provider. A decision URL change drops the decision
    model unless the same request sets one. The connection test covers the
    chat connection only, and a failing one never refuses the save.
    """
    return settings_service.save_llm_settings(db, body)


@router.post("/agent-llm/test")
def test_agent_llm_connection(
    body: AgentConnectionTestRequest,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentConnectionTestResult:
    """Test a connection without saving it. Blank fields use the saved values."""
    return settings_service.test_llm_connection(db, body)


@router.post("/agent-llm/decision-test")
def test_agent_decision_connection(
    body: AgentDecisionTestRequest,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentDecisionTestResult:
    """Post one question to the decision endpoint without saving anything."""
    return settings_service.test_llm_decision(db, body)


@router.get("/agent-models")
def get_agent_models(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
    *,
    refresh: bool = False,
) -> AgentModelsResponse:
    """The endpoint's catalogue merged with the curated rows."""
    return settings_service.agent_models(db, refresh=refresh)


@router.patch("/agent-models")
def patch_agent_model(
    body: AgentModelUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentModelsResponse:
    """Enable, disable or star one model."""
    return settings_service.update_agent_model(db, body)
