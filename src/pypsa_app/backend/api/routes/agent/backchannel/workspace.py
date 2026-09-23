"""Agent workspace creation and status."""

import contextlib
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
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.schemas.agent import (
    AgentWorkspaceCreate,
    AgentWorkspaceCreatedResponse,
)
from pypsa_app.backend.schemas.project import WorkspaceStatusResponse
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workspace import (
    begin_workspace_attempt,
    ensure_ground_truth,
    pin_workspace_workflow,
    record_workspace_failure,
    workspace_status,
)
from pypsa_app.backend.tasks import create_workspace_flow, queue_task
from pypsa_app.backend.utils.errors import sanitize_task_error

router = APIRouter()


@router.post("/workspace")
async def create_agent_workspace(
    body: AgentWorkspaceCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentWorkspaceCreatedResponse:
    """Clone and pin the session project's workflow in the background. Once only."""
    project = context.project
    if workspace_status(project) == "ready" or project.workflow_sha is not None:
        raise HTTPException(409, "project already has a workspace")
    workflow_url, ref = pin_workspace_workflow(db, project, body.workflow, body.ref)
    begin_workspace_attempt(db, project)
    try:
        queued = await queue_task(
            create_workspace_flow,
            owner=context.user,
            db=db,
            label="Workspace clone",
            project_id=str(project.id),
            workflow_url=workflow_url,
            ref=ref,
        )
    except Exception as exc:
        # The pin already committed above, so if it never even made it onto a
        # queue, nothing else will ever run the flow's own failure path.
        record_workspace_failure(project.id, sanitize_task_error(exc))
        raise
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
def get_agent_workspace(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> WorkspaceStatusResponse:
    """Report the session project's workspace status, repairing the pin lazily."""
    project = context.project
    with contextlib.suppress(GitError):
        ensure_ground_truth(db, project)
    return WorkspaceStatusResponse(
        status=workspace_status(project),
        error=project.workspace_error,
        workflow_url=project.workflow_url,
        workflow_ref=project.workflow_ref,
        workflow_sha=project.workflow_sha,
    )
