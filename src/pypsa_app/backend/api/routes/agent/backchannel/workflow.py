"""Agent workflow clone."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentWorkflowClone,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workflow import prepare_workflow_clone
from pypsa_app.backend.services.tasks.queue import queue_task

router = APIRouter()


@router.post("/workflow")
async def create_agent_workflow_clone(
    body: AgentWorkflowClone,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentWorkflowClonedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    project = context.project
    url, ref = await prepare_workflow_clone(db, project, body.workflow, body.ref)
    queued = await queue_task(
        db,
        kind="clone",
        owner=context.user,
        project=project,
        label="Workflow clone",
        payload={"project_id": str(project.id), "url": url, "ref": ref},
        group_key=f"project:{project.id}",
    )
    monitor = arm_monitor(
        db,
        session=context.turn.session,
        kind=MonitorKind.TASK,
        subject_id=uuid.UUID(queued.task_id),
        name="workflow clone",
        message="Started workflow clone.",
    )
    return AgentWorkflowClonedResponse(task_id=queued.task_id, monitor_id=monitor.id)
