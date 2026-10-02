"""Agent workdir write guard lookup."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import AgentLiveRunResponse
from pypsa_app.backend.services.projects.workdir import live_run

router = APIRouter()


@router.get("/workdir/live-run")
def get_workdir_live_run(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentLiveRunResponse:
    """The run blocking workdir writes on the session's project, if any."""
    run = live_run(db, context.project)
    if run is None:
        return AgentLiveRunResponse(
            run_id=None, status=None, name=None, cancellable=False
        )
    return AgentLiveRunResponse(
        run_id=run.id,
        status=run.status.value,
        name=run.configfile or run.workflow,
        cancellable=run.agent_session_id == context.turn.session.id,
    )
