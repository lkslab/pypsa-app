"""Agent run creation and status."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_backend_registry, get_db
from pypsa_app.backend.schemas.agent import (
    AgentRunCancelResponse,
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

router = APIRouter()


@router.post("/runs", status_code=201)
async def create_agent_run(
    body: AgentRunCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir, in place for a registered
    project.
    """
    return await turn_actions.start_session_run(
        db,
        context.access,
        context.turn.session,
        registry,
        configfile=body.configfile,
        targets=body.targets,
        snakemake_args=body.snakemake_args,
        pull=body.pull,
        backend=body.backend,
    )


@router.get("/runs/{run_id}")
def get_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    log_lines: Annotated[int, Query(ge=0, le=200)] = 0,
) -> AgentRunStatusResponse:
    """Status of a run on this turn's project, read from the DB only.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so this never calls the backend. A run on another project is a 404,
    same as a missing one, to not leak it.
    """
    return turn_actions.session_run_view(
        db, context.access, context.turn.session, run_id, log_lines=log_lines
    )


@router.post("/runs/{run_id}/cancel")
def cancel_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunCancelResponse:
    """Cancel a run this session dispatched, a 403 for any other run.

    A run a worker holds only gets the cancel flag and answers ``cancelled: true,
    cancelling: true``, a settled run answers ``cancelled: false``.
    """
    return turn_actions.cancel_session_run_action(
        db, context.access, context.turn.session, run_id
    )
