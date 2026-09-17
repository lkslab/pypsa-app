"""Workflow clone config discovery, so the assistant knows what it can run."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import AgentWorkflowConfigsResponse
from pypsa_app.backend.services.agent.workflow_configs import (
    WorkflowConfigError,
    list_workflow_configs,
)
from pypsa_app.backend.services.project_workdir import has_workflow_clone, project_dir

router = APIRouter()


@router.get("/workflow-configs")
def get_agent_workflow_configs(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentWorkflowConfigsResponse:
    """The session project's own config files, to pick one to run.

    Reads the clone itself, never the knowledge base's shipped baseline
    fixtures, so a real project's configs (e.g.
    `config/test/config.validator.yaml`) show up here.
    """
    project = context.project
    if not has_workflow_clone(project):
        msg = "The project has no workflow checkout yet. Clone one first."
        raise WorkflowConfigError(msg)
    return AgentWorkflowConfigsResponse(
        configs=list_workflow_configs(project_dir(project))
    )
