"""The statistics route: one metric over one or several networks."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_body_project
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.statistics import (
    StatisticsRequest,
    StatisticsResponse,
)
from pypsa_app.backend.services.networks.store import require_network
from pypsa_app.backend.services.statistics.service import (
    statistics_query,
    statistics_table,
)

router = APIRouter()


@router.post("", dependencies=[Depends(rate_limit_expensive)])
def post_statistics(
    body: StatisticsRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> StatisticsResponse:
    """A statistic computed fresh from the networks' records.

    404 for an unknown project, one the caller may not view, or a network path
    that is no record in it.
    """
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.VIEWER, request=request
    )
    query = statistics_query(body.networks, body.query)
    records = [require_network(project, path) for path in query.networks]
    table = statistics_table(query, records)
    return StatisticsResponse.model_validate(table, from_attributes=True)
