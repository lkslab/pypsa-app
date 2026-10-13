"""Chart creation over a scoped credential: the agent stores a recipe call and
gets back the directive to paste, never the spec."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.charts import (
    AgentChartResponse,
    ChartCreate,
    ChartSourceInfo,
)
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.charts.registry import source_infos
from pypsa_app.backend.services.charts.store import create_chart

router = APIRouter()


@router.get("/charts/recipes", dependencies=[Depends(get_turn_context)])
def agent_chart_recipes() -> list[ChartSourceInfo]:
    """Every chart source with its forms and query schema."""
    return source_infos()


@router.post("/charts", status_code=201)
def agent_create_chart(
    body: ChartCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentChartResponse:
    """Store a chart on the turn's project; 404 for a network outside it."""
    created = create_chart(
        db,
        context.project,
        source=body.recipe,
        network_ids=body.networks,
        params=body.params,
        user=context.user,
    )
    chart = created.chart
    return AgentChartResponse(
        chart_id=chart.id,
        directive=chart_directive(chart.id),
        title=chart.meta["title"],
        lint=created.lint,
    )
