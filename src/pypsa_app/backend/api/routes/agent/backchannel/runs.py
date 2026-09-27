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
    require_editor,
)
from pypsa_app.backend.models import MonitorKind, Run
from pypsa_app.backend.schemas.agent import (
    AgentOverlayFile,
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunScenario,
    AgentRunStatusResponse,
    AgentSharedResources,
)
from pypsa_app.backend.services.agent.bundle import bundle_run_submission
from pypsa_app.backend.services.agent.monitors import (
    FAILURE_STATUSES,
    arm_monitor,
    log_tail,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.failures import status_failed_jobs

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/runs", status_code=201)
async def create_agent_run(
    body: AgentRunCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir.

    A provisioned project runs its workflow checkout in place. A registered
    project runs the user's checkout in place, like the runs route. One
    creation path for every backend, ``dispatch_run`` picks the flow that
    executes it.
    """
    user = context.user
    session = context.turn.session
    project = context.project

    # JobCreate has no targets field, so targets ride the tail of snakemake_args.
    snakemake_args = (body.snakemake_args or []) + (body.targets or []) or None
    backend, workflow = resolve_run_target(
        db,
        user=user,
        project=project,
        backend_id=body.backend_id,
        extra_files=None,
        registry=registry,
    )

    params = RunCreateParams(
        workflow=workflow,
        configfile=body.configfile,
        snakemake_args=snakemake_args,
        pull=body.pull,
        agent_session_id=session.id,
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=body.configfile,
        message=f"Started run {run.id} ({body.configfile}).",
    )
    logger.info(
        "Agent run created",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentRunCreatedResponse(
        run_id=run.id,
        status=run.status,
        name=body.configfile,
        monitor_id=monitor.id,
    )


@router.get("/runs/{run_id}")
def get_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunStatusResponse:
    """Status of a run linked to this turn's session, read from the DB.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so the status never calls the backend. A failed run carries its
    log tail, the same lines the resume message shows, for the
    diagnostician; a bundle run carries its submission, every scenario with
    the network it produced, for the results analyst. A run not linked to
    this session is a 404, same as a missing one, to not leak it.
    """
    run = db.get(Run, run_id)
    if run is None or run.agent_session_id != context.turn.session.id:
        raise HTTPException(404, "Run not found")
    bundle = bundle_run_submission(db, run)
    shared = bundle.shared_resources if bundle else None
    failed_jobs = status_failed_jobs(run)
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        kind=run.kind,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
        log_tail=log_tail(run) if run.status in FAILURE_STATUSES else None,
        model=bundle.model if bundle else None,
        submission=bundle.submission if bundle else None,
        scenarios=[
            AgentRunScenario(
                name=scenario.name,
                network_path=scenario.network_path,
                verdict=scenario.verdict,
            )
            for scenario in (bundle.scenarios if bundle else [])
        ],
        verdict=bundle.verdict if bundle else None,
        failed_scenarios=list(bundle.failed_scenarios) if bundle else [],
        configfile=run.configfile,
        scenarios_file=bundle.scenarios_file if bundle else None,
        shared_resources=AgentSharedResources.model_validate(shared)
        if shared
        else None,
        overlay_files=[
            AgentOverlayFile.model_validate(f)
            for f in (bundle.overlay_files if bundle else [])
        ],
        status_reason=run.status_reason,
        error=run.error,
        failed_job=failed_jobs[0] if failed_jobs else None,
        failed_jobs=failed_jobs,
    )
