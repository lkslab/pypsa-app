"""Agent bundle submission."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import AgentBundleSubmitResponse
from pypsa_app.backend.services.agent.bundle import (
    MANIFEST_NAME,
    read_manifest,
    submit_bundle,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workdir import SESSION_RUNS_DIR
from pypsa_app.backend.services.runs.dispatch import get_user_backends

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch it as a bundle run.

    No request body. The model, variant, and every input are read off the
    session's own artifacts, never handed in by the caller.
    """
    user = context.user
    session = context.turn.session
    project = context.project

    available = get_user_backends(user, db)
    if not available:
        raise HTTPException(503, "No execution backends available")
    if len(available) > 1:
        raise HTTPException(
            400, "backend_id is required when multiple backends are available"
        )
    backend = available[0]

    run, index = await submit_bundle(
        db, user=user, session=session, project=project, backend=backend
    )

    manifest = read_manifest(project, session.id, index)
    name = f"bundle-o{index}"
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=name,
        message=f"Submitted bundle run {run.id} ({name}).",
    )
    logger.info(
        "Agent bundle submitted",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentBundleSubmitResponse(
        run_id=run.id,
        name=name,
        status=run.status,
        model=manifest["model"],
        variant=manifest["variant"],
        configfile=manifest["configfile"],
        targets=manifest["targets"],
        manifest_path=f"{SESSION_RUNS_DIR}/{index}/{MANIFEST_NAME}",
        monitor_id=monitor.id,
    )
