"""Agent network listing and ad hoc SQL query."""

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import (
    AgentNetworkListed,
    AgentNetworkQuery,
    AgentNetworkQueryResponse,
)
from pypsa_app.backend.services.agent.landing import project_networks
from pypsa_app.backend.services.networks.queries import get_project_network
from pypsa_app.backend.services.networks.sql import query_record

router = APIRouter()


@router.get("/networks")
def list_agent_networks(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[AgentNetworkListed]:
    """The session project's networks, the summary the landing block carries."""
    return [
        AgentNetworkListed.model_validate(info)
        for info in project_networks(db, context.project)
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
    network = get_project_network(db, context.project.id, network_id)
    result = query_record(Path(network.record_path), body.sql)
    return AgentNetworkQueryResponse(**result)
