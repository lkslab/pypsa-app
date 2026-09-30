"""Agent bundle submission."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentBundleSubmitRequest,
    AgentBundleSubmitResponse,
)
from pypsa_app.backend.services.agent.bundle import (
    MANIFEST_NAME,
    read_manifest,
    submit_bundle,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.projects.workdir import SESSION_RUNS_DIR
from pypsa_app.backend.services.runs.access import get_user_backends, select_backend

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    body: AgentBundleSubmitRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch it as a bundle run.

    The body only names a backend. The model, variant, and every input are
    read off the session's own artifacts, never handed in by the caller.
    Backend selection is `create_agent_run`'s, `submit_bundle` then refuses
    anything but the local backend.
    """
    user = context.user
    session = context.turn.session
    project = context.project

    backend = select_backend(get_user_backends(user, db), name=body.backend)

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
