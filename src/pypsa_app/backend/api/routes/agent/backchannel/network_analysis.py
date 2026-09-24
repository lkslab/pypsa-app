"""Agent statistics and figures over the project's networks.

The network analyst's door to a network by id: `n.statistics` per spec and
the app's standard figures, both computed in-process from the record, plus
one chart over several networks side by side. Sync routes, so the network
build runs in the threadpool.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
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
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkStatisticsResponse:
    """pypsa statistics over the session project's networks, per spec key."""
    results = agent_network_statistics(
        db,
        context.project,
        body.network_ids,
        [spec.model_dump() for spec in body.specs],  # type: ignore[misc]
    )
    return AgentNetworkStatisticsResponse(results=results)


# Declared before the per-network figure route, so "figures" never binds as
# a network id.
@router.post("/networks/figures/compare", status_code=201)
def draw_agent_network_comparison(
    body: AgentNetworkComparisonRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentNetworkComparisonResponse:
    """One chart over several of the project's networks, drawn from their records."""
    drawn = draw_network_comparison(
        db,
        context.project,
        context.turn.session_id,
        body.network_ids,
        kind=body.kind,
        name=body.name,
        title=body.title,
        caption=body.caption,
        figure_id=body.figure_id,
        bus_carrier=body.bus_carrier,
        quantity=body.quantity,
    )
    return AgentNetworkComparisonResponse(**drawn)


@router.post("/networks/{network_id}/figures", status_code=201)
def draw_agent_network_figure(
    network_id: uuid.UUID,
    body: AgentNetworkFigureRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentNetworkFigureResponse:
    """One of the app's standard network figures, drawn from the record."""
    drawn = draw_network_figure(
        db,
        context.project,
        context.turn.session_id,
        network_id,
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
