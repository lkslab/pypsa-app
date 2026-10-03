"""Backend registration from chat: probe an ssh alias, add it to the backends file."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_backend_registry, get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import (
    AgentBackendCreate,
    AgentBackendCreatedResponse,
)
from pypsa_app.backend.services.agent.backends import add_backend
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

router = APIRouter()


@router.post("/backends", status_code=201)
def create_agent_backend(
    body: AgentBackendCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> AgentBackendCreatedResponse:
    """Register `alias` as a slurm-ssh backend, live at once. Needs no project role."""
    del context
    result = add_backend(
        db,
        registry,
        alias=body.alias,
        name=body.name,
        remote_root=body.remote_root,
    )
    return AgentBackendCreatedResponse(
        name=result.name,
        entry=result.entry,
        profile_found=result.profile_found,
        profile_hint=result.profile_hint,
    )
