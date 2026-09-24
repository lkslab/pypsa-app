"""Agent workflow clone and status."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentWorkspaceCreate,
    AgentWorkspaceCreatedResponse,
)
from pypsa_app.backend.schemas.project import WorkspaceStatusResponse
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workflow import (
    WORKFLOW_CLONE_TAG,
    project_tag,
    resolve_workflow_selection,
    workflow_status,
)
from pypsa_app.backend.tasks import clone_workflow_flow, queue_task

router = APIRouter()


@router.post("/workspace")
async def create_agent_workspace(
    body: AgentWorkspaceCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentWorkspaceCreatedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    project = context.project
    info = await workflow_status(project)
    if info.status == "ready":
        raise HTTPException(409, "project already has a workflow")
    if info.status == "cloning":
        raise HTTPException(409, "workflow clone already in progress")
    url, ref = resolve_workflow_selection(body.workflow, body.ref)
    queued = await queue_task(
        clone_workflow_flow,
        owner=context.user,
        db=db,
        label="Workflow clone",
        tags=[WORKFLOW_CLONE_TAG, project_tag(project.id)],
        project_id=str(project.id),
        url=url,
        ref=ref,
    )
    monitor = arm_monitor(
        db,
        session=context.turn.session,
        kind=MonitorKind.TASK,
        subject_id=uuid.UUID(queued.task_id),
        name="workspace clone",
        message="Started workspace clone.",
    )
    return AgentWorkspaceCreatedResponse(task_id=queued.task_id, monitor_id=monitor.id)


@router.get("/workspace")
async def get_agent_workspace(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> WorkspaceStatusResponse:
    """Report the session project's workflow status."""
    info = await workflow_status(context.project)
    return WorkspaceStatusResponse(
        status=info.status,
        error=info.error,
        workflow_url=info.workflow_url,
        workflow_ref=None,
        workflow_sha=info.workflow_sha,
    )
