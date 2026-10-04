"""The statistics route: one metric over one or several networks."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, load_networks
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.statistics import StatisticsResponse
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.services.statistics.service import statistics_table

router = APIRouter()

MAX_ROWS = 100_000


@router.post("", dependencies=[Depends(rate_limit_expensive)])
def post_statistics(
    query: StatisticsQuery,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> StatisticsResponse:
    """A statistic computed fresh from the networks' records.

    404 for an unknown network, one the caller may not view, or one whose
    record has gone from disk.
    """
    networks = load_networks(db, query.networks, user)
    if any(network.record_missing for network in networks):
        raise HTTPException(404, "Network record not found")
    table = statistics_table(query, networks, max_rows=MAX_ROWS)
    return StatisticsResponse.model_validate(table, from_attributes=True)
