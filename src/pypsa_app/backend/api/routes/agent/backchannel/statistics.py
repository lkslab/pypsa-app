"""Agent statistics over a turn token, the same table the public route answers."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.statistics import StatisticsResponse
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.services.statistics.service import statistics_table

router = APIRouter()

MAX_ROWS = 100_000


@router.post("/statistics")
def agent_statistics(
    query: StatisticsQuery,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> StatisticsResponse:
    """A statistic over networks of the turn's project.

    404, same message either way, when a network is not in the session's
    project or its record has gone from disk, as in `query_agent_network`.
    """
    networks: list[Network] = []
    for network_id in query.networks:
        try:
            network = db.get(Network, UUID(network_id))
        except ValueError:
            network = None
        if (
            network is None
            or network.project_id != context.project.id
            or network.record_missing
        ):
            raise HTTPException(404, "Network not found")
        networks.append(network)
    table = statistics_table(query, networks, max_rows=MAX_ROWS)
    return StatisticsResponse.model_validate(table, from_attributes=True)
