"""Agent workflow clone."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentWorkflowClone,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workflow import clone_project_workflow

router = APIRouter()


@router.post("/workflow")
async def create_agent_workflow_clone(
    body: AgentWorkflowClone,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentWorkflowClonedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    queued = await clone_project_workflow(db, context.access, body.workflow, body.ref)
    monitor = arm_monitor(
        db,
        session=context.turn.session,
        kind=MonitorKind.TASK,
        subject_id=uuid.UUID(queued.task_id),
        name="workflow clone",
        message="Started workflow clone.",
    )
    return AgentWorkflowClonedResponse(task_id=queued.task_id, monitor_id=monitor.id)
