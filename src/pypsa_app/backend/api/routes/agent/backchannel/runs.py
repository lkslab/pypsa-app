"""Agent run creation and status."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_backend_registry, get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.schemas.agent import (
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentSiblingRun,
)
from pypsa_app.backend.services.agent.bundle import bundle_run_network
from pypsa_app.backend.services.agent.resume import FAILURE_STATUSES, log_tail
from pypsa_app.backend.services.backend_registry import BackendRegistry
from pypsa_app.backend.services.run_dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/runs", status_code=201)
async def create_agent_run(
    body: AgentRunCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir.

    A provisioned project runs its pinned workflow's workspace clone in
    place. A registered project runs the user's checkout in place, like the
    runs route. One creation path for every backend: ``dispatch_run`` picks
    the flow that executes it.
    """
    user = context.user
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project to run against")

    # Snakedispatch has no targets field, so targets ride the tail of snakemake_args.
    snakemake_args = (body.snakemake_args or []) + (body.targets or []) or None
    backend, workflow = resolve_run_target(
        db, user=user, project=project, backend_id=body.backend_id, extra_files=None
    )

    params = RunCreateParams(
        workflow=workflow,
        configfile=body.configfile,
        snakemake_args=snakemake_args,
        agent_session_id=session.id,
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )
    logger.info(
        "Agent run created",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentRunCreatedResponse(
        run_id=run.id,
        status=run.status,
        name=body.configfile,
    )


@router.get("/runs/{run_id}")
def get_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> AgentRunStatusResponse:
    """Status of a run linked to this turn's session, read from the DB.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so the status never calls snakedispatch. A failed run carries its
    log tail, the same lines the resume message shows, for the
    diagnostician; a bundle run carries the network it produced, its
    scenario and its sibling runs, for the results analyst. A run not linked
    to this session is a 404, same as a missing one, to not leak it.
    """
    run = db.get(Run, run_id)
    if run is None or run.agent_session_id != context.turn.session.id:
        raise HTTPException(404, "Run not found")
    network = bundle_run_network(db, run)
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        kind=run.kind,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
        log_tail=log_tail(run, registry) if run.status in FAILURE_STATUSES else None,
        network_path=network.network_path if network else None,
        model=network.model if network else None,
        scenario=network.scenario if network else None,
        submission=network.submission if network else None,
        configfile=run.configfile,
        siblings=[
            AgentSiblingRun(
                run_id=sibling.run_id,
                scenario=sibling.scenario,
                status=sibling.status,
                verdict=sibling.verdict,
                network_path=sibling.network_path,
            )
            for sibling in (network.siblings if network else [])
        ],
    )
