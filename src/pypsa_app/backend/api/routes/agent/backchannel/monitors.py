"""Explicit monitor arming, for a run or task the model did not itself start."""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.models import MonitorKind, Run
from pypsa_app.backend.schemas.agent import AgentMonitorArm, MonitorResponse
from pypsa_app.backend.services.agent.monitors import arm_by_subject, to_response

router = APIRouter()


@router.post("/monitors")
def create_agent_monitor(
    body: AgentMonitorArm,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> MonitorResponse:
    """Arm a watch over a project run the session did not start, or a task
    the caller queued in an earlier turn. Either way, viewer access is
    enough: arming only ever watches, it never dispatches anything new.
    """
    monitor = arm_by_subject(
        db,
        session=context.turn.session,
        user=context.user,
        project=context.project,
        subject_id=body.subject_id,
        timeout=timedelta(seconds=body.timeout) if body.timeout is not None else None,
    )
    run_status = None
    if monitor.kind == MonitorKind.RUN:
        run = db.get(Run, monitor.subject_id)
        run_status = run.status.value if run is not None else None
    return to_response(monitor, run_status)


__all__ = ["router"]
