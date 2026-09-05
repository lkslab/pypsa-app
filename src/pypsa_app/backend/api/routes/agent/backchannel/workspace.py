"""Agent workspace creation and status."""

import contextlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.schemas.agent import (
    AgentWorkspaceCreate,
    AgentWorkspaceCreatedResponse,
)
from pypsa_app.backend.schemas.project import WorkspaceStatusResponse
from pypsa_app.backend.services.workdir_git import GitReadError
from pypsa_app.backend.services.workspace import (
    WorkspaceRequestError,
    ensure_ground_truth,
    resolve_workspace_workflow,
    workspace_status,
)
from pypsa_app.backend.tasks import create_workspace_flow, queue_task

router = APIRouter()


@router.post("/workspace")
async def create_agent_workspace(
    body: AgentWorkspaceCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentWorkspaceCreatedResponse:
    """Clone and pin the session project's workflow in the background. Once only."""
    project = session_project(db, context)
    if workspace_status(project) == "ready" or project.workflow_sha is not None:
        raise HTTPException(409, "project already has a workspace")
    try:
        workflow_url = resolve_workspace_workflow(project, body.workflow)
    except WorkspaceRequestError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    queued = await queue_task(
        create_workspace_flow,
        owner=context.user,
        db=db,
        project_id=str(project.id),
        workflow_url=workflow_url,
        ref=body.ref,
    )
    return AgentWorkspaceCreatedResponse(task_id=queued.task_id)


@router.get("/workspace")
def get_agent_workspace(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> WorkspaceStatusResponse:
    """Report the session project's workspace status, repairing the pin lazily."""
    project = session_project(db, context)
    with contextlib.suppress(GitReadError):
        ensure_ground_truth(db, project)
    return WorkspaceStatusResponse(
        status=workspace_status(project),
        workflow_url=project.workflow_url,
        workflow_ref=project.workflow_ref,
        workflow_sha=project.workflow_sha,
    )
