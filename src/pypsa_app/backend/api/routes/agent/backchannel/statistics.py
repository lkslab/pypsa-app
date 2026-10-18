"""Agent statistics over a scoped credential, same table as the public route."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.backchannel_deps import TurnContext, get_turn_context
from pypsa_app.backend.schemas.statistics import (
    AgentStatisticsRequest,
    AgentStatisticsResponse,
)
from pypsa_app.backend.services.networks.store import require_network
from pypsa_app.backend.services.statistics.service import (
    statistics_query,
    statistics_table,
)

router = APIRouter()

# The rows the agent's tool shows the model; it keeps no more than this, so the
# rest are not serialized.
AGENT_ROWS = 200


@router.post("/statistics")
def agent_statistics(
    body: AgentStatisticsRequest,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentStatisticsResponse:
    """The first `AGENT_ROWS` rows of a statistic over the turn's project's networks.

    `body.networks` are record paths in the session's project, whose id the
    credential already carries. 404, same message either way, when one is no
    network record there, as in `query_agent_network`.
    """
    query = statistics_query(body.networks, body.query)
    records = [require_network(context.project, path) for path in query.networks]
    table = statistics_table(query, records)
    total = len(next(iter(table.columns.values()), []))
    return AgentStatisticsResponse(
        metric=table.metric,
        unit=table.unit,
        dimensions=table.dimensions,
        columns={name: cells[:AGENT_ROWS] for name, cells in table.columns.items()},
        total_rows=total,
    )
