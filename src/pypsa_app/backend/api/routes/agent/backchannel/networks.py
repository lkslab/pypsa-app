"""Agent network listing and promotion."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_run
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.models import Network, Project
from pypsa_app.backend.schemas.agent import AgentNetworkPromotedResponse
from pypsa_app.backend.schemas.project import PromoteRequest
from pypsa_app.backend.services.network_import import commit_imported_network
from pypsa_app.backend.services.project_workdir import promote_network

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/networks")
def list_agent_networks(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[dict[str, str]]:
    """Minimal network listing for the agent, scoped to the session's project.

    A project and its contents share one owner, so the project filter alone is
    already owner scoped. Sessions outside a project see everything they own.
    """
    session = context.turn.session
    scope = (
        Network.project_id == session.project_id
        if session.project_id is not None
        else Network.user_id == context.user.id
    )
    networks = db.scalars(select(Network).where(scope)).all()
    return [{"id": str(n.id), "name": n.name or ""} for n in networks]


@router.post("/networks/promote", status_code=201)
def promote_agent_network(
    body: PromoteRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkPromotedResponse:
    """Promote a produced network file in the session's project into a network."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project")
    run = None
    if body.run_id is not None:
        run = load_run(db, body.run_id)
        if run is None or run.project_id != project.id:
            raise HTTPException(422, "run does not belong to this project")
    try:
        network = promote_network(db, project, body.path, context.user, run)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    commit_imported_network(db, network)
    db.refresh(network)
    logger.info(
        "Agent network promoted",
        extra={
            "network_id": str(network.id),
            "created_by": context.user.username,
        },
    )
    return AgentNetworkPromotedResponse(network_id=network.id, name=network.name or "")
