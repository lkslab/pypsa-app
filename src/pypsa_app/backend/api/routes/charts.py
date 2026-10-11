"""Charts: stored recipe calls over a project's networks, rendered on read.

Routes carry the HTTP concerns only. Recipe lookup, validation, the render
cache and network resolution live in `services.charts`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_db,
    require_chart,
    require_project,
)
from pypsa_app.backend.models import Chart, Project, ProjectRole
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.charts import (
    ChartCreate,
    ChartListItem,
    ChartNetwork,
    ChartResponse,
    RecipeInfo,
)
from pypsa_app.backend.services.charts.registry import recipe_infos
from pypsa_app.backend.services.charts.render import render_chart
from pypsa_app.backend.services.charts.store import create_chart, list_charts

router = APIRouter()


@router.get("/charts/recipes")
def get_chart_recipes() -> list[RecipeInfo]:
    """Every registered recipe with its params schema."""
    return recipe_infos()


@router.get("/charts/{chart_id}", dependencies=[Depends(rate_limit_expensive)])
def get_chart_route(
    auth: Annotated[Authorized[Chart], Depends(require_chart())],
    db: Annotated[Session, Depends(get_db)],
) -> ChartResponse:
    """A chart with its spec, rendered from the networks' current records.

    404 for an unknown chart, one whose project the caller holds no role on, or
    one of whose networks is gone.
    """
    rendered = render_chart(db, auth.model)
    chart = rendered.chart
    return ChartResponse(
        id=chart.id,
        project_id=chart.project_id,
        recipe=chart.recipe,
        params=chart.params,
        network_ids=chart.network_ids,
        meta=chart.meta,
        networks=[ChartNetwork(**n) for n in rendered.networks],
        spec=rendered.spec,
    )


@router.get("/projects/{project_id}/charts")
def list_project_charts(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> list[ChartListItem]:
    """The project's charts, newest first."""
    return [ChartListItem.model_validate(c) for c in list_charts(db, auth.model.id)]


@router.post("/projects/{project_id}/charts", status_code=201)
def create_project_chart(
    body: ChartCreate,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> ChartListItem:
    """Store a recipe call over the project's networks (editor)."""
    created = create_chart(
        db,
        auth.model,
        recipe=body.recipe,
        network_ids=body.networks,
        params=body.params,
        user=auth.user,
    )
    return ChartListItem.model_validate(created.chart)
