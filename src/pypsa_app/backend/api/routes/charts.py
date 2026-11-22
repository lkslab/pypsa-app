"""Charts: stateless renders of an inline definition over a project's networks.

Routes carry the HTTP concerns only. Definition validation, the render cache and
network resolution live in `services.charts`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_body_project
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.charts import ChartRenderBody, ChartRenderResponse
from pypsa_app.backend.services.charts.render import render_chart_request

router = APIRouter()


@router.post(
    "/charts/render",
    dependencies=[Depends(rate_limit_expensive)],
)
async def render_chart_route(
    body: ChartRenderBody,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ChartRenderResponse:
    """Draw a chart definition fresh from the networks' current records.

    404 for an unknown project, one the caller may not view, or a network path
    that is no record in it (naming the path); 422 for a definition the union
    refuses (unknown source or form, invalid query, too many networks) or a
    facet the form does not draw. A file-bound chart answers a file the hub
    cannot serve with the files door's status and body: 409 for remote, filling
    and live, 413 for too_large, 404 for missing.
    """
    access = resolve_body_project(db, user, body.project_id, request=request)
    return await render_chart_request(db, access.project, body.definition)
