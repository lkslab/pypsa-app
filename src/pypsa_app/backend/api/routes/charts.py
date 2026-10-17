"""Charts: stateless renders of an inline definition over a project's networks.

Routes carry the HTTP concerns only. Definition validation, the render cache and
network resolution live in `services.charts`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_body_project
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.charts import (
    ChartRenderRequest,
    ChartRenderResponse,
    ChartSourceInfo,
)
from pypsa_app.backend.services.charts.registry import source_infos
from pypsa_app.backend.services.charts.render import render_chart_response

router = APIRouter()


@router.get("/charts/sources", openapi_extra=SCOPED_CREDENTIAL_ROUTE)
def get_chart_sources() -> list[ChartSourceInfo]:
    """Every chart source with its forms and query schema."""
    return source_infos()


@router.post(
    "/charts/render",
    dependencies=[Depends(rate_limit_expensive)],
    openapi_extra=SCOPED_CREDENTIAL_ROUTE,
)
def render_chart_route(
    body: ChartRenderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ChartRenderResponse:
    """Draw a chart definition fresh from the networks' current records.

    404 for an unknown project, one the caller may not view, or a network path
    that is no record in it (naming the path); 422 for an unknown source or
    form, an invalid query or too many networks.
    """
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.VIEWER, request=request
    )
    return render_chart_response(project, body)
