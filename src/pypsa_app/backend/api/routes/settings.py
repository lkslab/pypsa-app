"""The instance-wide assistant connection and its curated model catalogue.

Every route requires SYSTEM_MANAGE. Mounted under /api/v1/settings/ rather
than the admin router, so local mode reaches it through its synthetic admin
while the admin router itself stays server-only.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_admin
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.settings import (
    AgentConnectionTestRequest,
    AgentConnectionTestResult,
    AgentLLMSaveResponse,
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
    AgentModelsResponse,
    AgentModelUpdate,
    InstanceSettingsResponse,
    SettingField,
    SettingWrite,
)
from pypsa_app.backend.services import llm, settings_page

router = APIRouter()


@router.get("/agent-llm")
def get_agent_llm_settings(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> AgentLLMSettingsResponse:
    """The resolved connection. Never returns a key, only whether one is set."""
    return llm.llm_settings(db)


@router.put("/agent-llm")
def update_agent_llm_settings(
    body: AgentLLMSettingsUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],
) -> AgentLLMSaveResponse:
    """Set or clear each override. A null field clears it back to env.

    A base URL change drops every curated model, since the enabled set only
    ever describes one provider. A failing connection test never refuses the
    save.
    """
    return llm.save_llm_settings(db, body, actor=str(admin.id))


@router.post("/agent-llm/test")
def test_agent_llm_connection(
    body: AgentConnectionTestRequest,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> AgentConnectionTestResult:
    """Test a connection without saving it. Blank fields use the saved values."""
    return llm.test_llm_connection(db, body)


@router.get("/agent-models")
def get_agent_models(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
    *,
    refresh: bool = False,
) -> AgentModelsResponse:
    """The endpoint's catalogue merged with the curated rows."""
    return llm.agent_models(db, refresh=refresh)


@router.patch("/agent-models")
def patch_agent_model(
    body: AgentModelUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> AgentModelsResponse:
    """Enable, disable or star one model."""
    return llm.update_agent_model(db, body)


@router.get("/instance")
def get_instance_settings(
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> InstanceSettingsResponse:
    """Every setting in scope for the running mode. A secret reports only `is_set`."""
    return settings_page.instance_settings()


@router.put("/instance/{name}")
def put_instance_setting(
    name: str,
    body: SettingWrite,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],
) -> SettingField:
    """Validate and store one override. A null value clears it."""
    return settings_page.write_field(db, name, body.value, actor=str(admin.id))


@router.delete("/instance/{name}")
def delete_instance_setting(
    name: str,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],
) -> SettingField:
    """Clear the override, back to the environment or the default."""
    return settings_page.write_field(db, name, None, actor=str(admin.id))
