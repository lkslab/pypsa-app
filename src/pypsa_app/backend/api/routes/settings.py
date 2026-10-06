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
    AgentBootstrapRefusal,
    AgentConnectionTestRequest,
    AgentConnectionTestResult,
    AgentLLMSaveResponse,
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
    AgentModelEntry,
    AgentModelsResponse,
    AgentModelUpdate,
)
from pypsa_app.backend.services.agent import llm

router = APIRouter()


def _llm_response(db: Session) -> AgentLLMSettingsResponse:
    base_url, has_api_key, configured = llm.connection_settings(db)
    return AgentLLMSettingsResponse(
        base_url=base_url, has_api_key=has_api_key, configured=configured
    )


def _test_result(result: llm.ConnectionTest) -> AgentConnectionTestResult:
    return AgentConnectionTestResult(
        outcome=result.outcome,
        model_count=result.model_count,
        probed_model=result.probed_model,
        status_code=result.status_code,
        message=result.message,
    )


def _models_response(view: llm.ModelsView) -> AgentModelsResponse:
    return AgentModelsResponse(
        models=[
            AgentModelEntry(
                id=m.id,
                context_length=m.context_length,
                enabled=m.enabled,
                default=m.default,
                available=m.available,
                probe_status=m.probe_status,
                probe_message=m.probe_message,
                probe_checked_at=m.probe_checked_at,
            )
            for m in view.models
        ],
        bootstrap_refusal=(
            AgentBootstrapRefusal(
                message=view.bootstrap_refusal.message,
                checked_at=view.bootstrap_refusal.checked_at,
            )
            if view.bootstrap_refusal is not None
            else None
        ),
        error=view.error,
    )


@router.get("/agent-llm")
def get_agent_llm_settings(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentLLMSettingsResponse:
    """The resolved connection. Never returns the key, only whether one is set."""
    return _llm_response(db)


@router.put("/agent-llm")
def update_agent_llm_settings(
    body: AgentLLMSettingsUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentLLMSaveResponse:
    """Set or clear each override. A null field clears it back to env.

    A base URL change drops every curated model, since the enabled set only
    ever describes one provider. The saved connection is then tested and the
    result attached, a failing test never refuses the save.
    """
    llm.save_connection(db, body.model_dump(exclude_unset=True))
    tested = (
        llm.test_connection(db, None, None)
        if llm.resolve_connection(db) is not None
        else None
    )
    return AgentLLMSaveResponse(
        **_llm_response(db).model_dump(),
        test=_test_result(tested) if tested is not None else None,
    )


@router.post("/agent-llm/test")
def test_agent_llm_connection(
    body: AgentConnectionTestRequest,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentConnectionTestResult:
    """Test a connection without saving it. Blank fields use the saved values."""
    return _test_result(llm.test_connection(db, body.base_url, body.api_key))


@router.get("/agent-models")
def get_agent_models(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
    *,
    refresh: bool = False,
) -> AgentModelsResponse:
    """The endpoint's catalogue merged with the curated rows."""
    return _models_response(llm.list_models(db, refresh=refresh))


@router.patch("/agent-models")
def patch_agent_model(
    body: AgentModelUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> AgentModelsResponse:
    """Enable, disable or star one model."""
    return _models_response(
        llm.update_model(db, body.id, enabled=body.enabled, default=body.default)
    )
