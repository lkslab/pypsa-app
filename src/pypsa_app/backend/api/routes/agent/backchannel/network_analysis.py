"""Agent statistics over the project's networks, off their records.

The network analyst's door to a network by record path: `n.statistics` per
spec, computed in-process from the record. Sync route, so the network build
runs in the threadpool.
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import (
    AgentNetworkStatisticsRequest,
    AgentNetworkStatisticsResponse,
)
from pypsa_app.backend.services.agent.network_data import agent_network_statistics

router = APIRouter()


@router.post("/networks/statistics")
def agent_network_statistics_route(
    body: AgentNetworkStatisticsRequest,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkStatisticsResponse:
    """pypsa statistics over the session project's networks, per spec key."""
    results = agent_network_statistics(
        context.project,
        body.paths,
        [spec.model_dump() for spec in body.specs],
    )
    return AgentNetworkStatisticsResponse(results=results)
