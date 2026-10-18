"""Agent bundle submission."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import (
    AgentBundleSubmitRequest,
    AgentBundleSubmitResponse,
)
from pypsa_app.backend.services.agent import turn_actions

router = APIRouter()


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    body: AgentBundleSubmitRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch it as a bundle run.

    The body only names a backend. The model and every input are
    read off the session's own artifacts, never handed in by the caller.
    Backend selection is `create_agent_run`'s, `submit_bundle` then refuses
    anything but the local backend.
    """
    return await turn_actions.submit_session_bundle(
        db, context.access, context.turn.session, backend=body.backend
    )
