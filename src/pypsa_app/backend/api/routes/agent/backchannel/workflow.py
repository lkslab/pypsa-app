"""Agent workflow clone."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import (
    AgentWorkflowClone,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent import turn_actions

router = APIRouter()


@router.post("/workflow")
async def create_agent_workflow_clone(
    body: AgentWorkflowClone,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentWorkflowClonedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    return await turn_actions.clone_session_workflow(
        db,
        context.access,
        context.turn.session,
        workflow=body.workflow,
        ref=body.ref,
    )
