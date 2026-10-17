"""Agent run creation and status."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.api.deps import get_backend_registry, get_db
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentRunCancelResponse,
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.agent.run_view import build_run_view, get_project_run
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.dispatch import (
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
    context: Annotated[TurnContext, Depends(require_editor)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir.

    A provisioned project runs its workflow checkout in place. A registered
    project runs the user's checkout in place, like the runs route. One
    creation path for every backend, ``dispatch_run`` queues the job that
    executes it.
    """
    user = context.user
    session = context.turn.session
    project = context.project

    # JobCreate has no targets field, so targets ride the tail of snakemake_args,
    # behind a "--" so no preceding nargs flag such as --configfile eats them.
    snakemake_args = (
        (body.snakemake_args or []) + (["--", *body.targets] if body.targets else [])
    ) or None
    backend, workflow = resolve_run_target(
        db,
        user=user,
        project=project,
        registry=registry,
        backend_name=body.backend,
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
    log_lines: Annotated[int, Query(ge=0, le=200)] = 0,
) -> AgentRunStatusResponse:
    """Status of a run on this turn's project, read from the DB only.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so this never calls the backend. A run on another project is a 404,
    same as a missing one, to not leak it.
    """
    run = get_project_run(db, context.project, run_id)
    return build_run_view(run, session_id=context.turn.session.id, log_lines=log_lines)


@router.post("/runs/{run_id}/cancel")
def cancel_agent_run(
    run_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentRunCancelResponse:
    """Cancel a run this session dispatched.

    A run no worker holds is settled, its job stop and callback run after the
    response. A held run only gets the cancel flag and answers
    ``cancelled: true, cancelling: true``. A run already settled answers
    ``cancelled: false``. A run the user or another session started is a 403,
    the same 404 scope as the status read.
    """
    run = get_project_run(db, context.project, run_id)
    outcome = control.cancel_session_run(db, run, context.turn.session.id)
    if outcome is not None:
        control.schedule_cancel_followup(background_tasks.add_task, run.id, outcome)
        message = (
            "Agent run cancelled"
            if outcome.settled
            else ("Agent run cancellation requested")
        )
        logger.info(message, extra={"run_id": str(run.id)})
    return AgentRunCancelResponse(
        run_id=run.id,
        status=run.status,
        cancelled=outcome is not None,
        cancelling=outcome is not None and not outcome.settled,
    )
