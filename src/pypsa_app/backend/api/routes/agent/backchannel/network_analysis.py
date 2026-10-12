"""Agent statistics and figures over the project's networks.

The network analyst's door to a network by id: `n.statistics` per spec and
the app's standard figures, both computed in-process from the record, plus
one chart over several networks side by side. Sync routes, so the network
build runs in the threadpool.
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.schemas.agent import (
    AgentNetworkComparisonRequest,
    AgentNetworkComparisonResponse,
    AgentNetworkFigureRequest,
    AgentNetworkFigureResponse,
    AgentNetworkStatisticsRequest,
    AgentNetworkStatisticsResponse,
)
from pypsa_app.backend.services.agent.network_data import agent_network_statistics
from pypsa_app.backend.services.agent.network_figures import (
    draw_network_comparison,
    draw_network_figure,
)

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


# Declared before the per-network figure route, so "figures" never binds as
# a network path.
@router.post("/networks/figures/compare", status_code=201)
def draw_agent_network_comparison(
    body: AgentNetworkComparisonRequest,
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentNetworkComparisonResponse:
    """One chart over several of the project's networks, drawn from their records."""
    drawn = draw_network_comparison(
        context.project,
        context.turn.session_id,
        body.paths,
        kind=body.kind,
        name=body.name,
        title=body.title,
        caption=body.caption,
        figure_id=body.figure_id,
        bus_carrier=body.bus_carrier,
        quantity=body.quantity,
    )
    return AgentNetworkComparisonResponse(**drawn)


@router.post("/networks/{network_path:path}/figures", status_code=201)
def draw_agent_network_figure(
    network_path: str,
    body: AgentNetworkFigureRequest,
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentNetworkFigureResponse:
    """One of the app's standard network figures, drawn from the record."""
    drawn = draw_network_figure(
        context.project,
        context.turn.session_id,
        network_path,
        kind=body.kind,
        name=body.name,
        title=body.title,
        caption=body.caption,
        figure_id=body.figure_id,
        bus_carrier=body.bus_carrier,
        quantity=body.quantity,
        resample=body.resample,
    )
    return AgentNetworkFigureResponse(**drawn)
