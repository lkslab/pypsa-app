"""Agent network listing and ad hoc SQL query over a network record."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import (
    AgentNetworkListed,
    AgentNetworkQuery,
    AgentNetworkQueryResponse,
)
from pypsa_app.backend.services.agent.landing import project_networks
from pypsa_app.backend.services.networks.sql import query_record
from pypsa_app.backend.services.networks.store import require_network

router = APIRouter()


@router.get("/networks")
def list_agent_networks(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[AgentNetworkListed]:
    """The session project's networks, the summary the landing block carries."""
    return [
        AgentNetworkListed.model_validate(info)
        for info in project_networks(context.project)
    ]


@router.post("/networks/query")
def query_agent_network(
    body: AgentNetworkQuery,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkQueryResponse:
    """Run a read-only SQL query against a network's record.

    404, same message either way, when the path is no network record in the
    session's project.
    """
    record_dir = require_network(context.project, body.path)
    result = query_record(record_dir, body.sql)
    return AgentNetworkQueryResponse(**result)
