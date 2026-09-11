"""Agent bundle submission."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.schemas.agent import (
    AgentBundleRunSubmitted,
    AgentBundleSubmitResponse,
)
from pypsa_app.backend.services.agent.bundle import (
    bundle_run_key,
    manifest_relpath,
    read_manifest,
    submit_bundle,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch one run per scenario.

    No request body. The model, the frame and every scenario are read off
    the session's own artifacts, never handed in by the caller.
    """
    user = context.user
    session = context.turn.session
    project = session_project(db, context)

    runs, index = await submit_bundle(db, user=user, session=session, project=project)

    submitted: list[AgentBundleRunSubmitted] = []
    model = "pypsa-eur"
    for run in runs:
        key = bundle_run_key(run.configfile or "")
        if key is None:  # pragma: no cover - submit_bundle wrote the path itself
            continue
        manifest = read_manifest(project, session.id, key)
        model = manifest["model"]
        submitted.append(
            AgentBundleRunSubmitted(
                run_id=run.id,
                name=f"bundle-s{index}-{key.scenario}",
                status=run.status,
                scenario=key.scenario,
                configfile=manifest["configfile"],
                targets=manifest["targets"],
                manifest_path=manifest_relpath(key),
            )
        )
    logger.info(
        "Agent bundle submitted",
        extra={
            "run_ids": [str(run.id) for run in runs],
            "submission": index,
            "created_by": user.username,
        },
    )
    return AgentBundleSubmitResponse(submission=index, model=model, runs=submitted)
