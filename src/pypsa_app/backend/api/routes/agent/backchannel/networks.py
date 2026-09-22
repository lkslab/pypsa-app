"""Agent network listing, ad hoc SQL query, and promotion."""

import logging
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_run
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.agent import (
    AgentNetworkListItem,
    AgentNetworkPromotedResponse,
    AgentNetworkQuery,
    AgentNetworkQueryResponse,
)
from pypsa_app.backend.schemas.project import PromoteRequest
from pypsa_app.backend.services.networks.importer import commit_imported_network
from pypsa_app.backend.services.networks.sql import query_record
from pypsa_app.backend.services.projects.workdir import promote_network

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/networks")
def list_agent_networks(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[AgentNetworkListItem]:
    """Network listing for the agent, scoped to the session's project.

    A network whose record has gone from disk is omitted - it would 404 the
    moment a query tried to reach it anyway.
    """
    networks = db.scalars(
        select(Network).where(Network.project_id == context.project.id)
    ).all()
    return [
        AgentNetworkListItem(id=n.id, name=n.name or "", record_path=n.record_path)
        for n in networks
        if not n.record_missing
    ]


@router.post("/networks/{network_id}/query")
def query_agent_network(
    network_id: UUID,
    body: AgentNetworkQuery,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkQueryResponse:
    """Run a read-only SQL query against a network's record.

    404, same message either way, when the network is not in the session's
    project or its record has gone from disk - a listing mismatch should not
    let the model tell "not mine" apart from "record gone".
    """
    network = db.get(Network, network_id)
    if (
        network is None
        or network.project_id != context.project.id
        or network.record_missing
    ):
        raise HTTPException(404, "Network not found")
    result = query_record(Path(network.record_path), body.sql)
    return AgentNetworkQueryResponse(**result)


@router.post("/networks/promote", status_code=201)
def promote_agent_network(
    body: PromoteRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentNetworkPromotedResponse:
    """Promote a produced network file in the session's project into a network."""
    project = context.project
    run = None
    if body.run_id is not None:
        run = load_run(db, body.run_id)
        if run is None or run.project_id != project.id:
            raise HTTPException(422, "run does not belong to this project")
    network = promote_network(db, project, body.path, run)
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
