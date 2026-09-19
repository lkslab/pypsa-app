import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, load_networks
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.statistics import (
    BatchStatisticsParams,
    StatisticsParams,
)
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.tasks import (
    get_statistics_batch_flow,
    get_statistics_flow,
    queue_task,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/", dependencies=[Depends(rate_limit_expensive)])
async def get_statistics(
    body: StatisticsParams,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> TaskQueuedResponse:
    """Get raw statistics data without plotting"""
    networks = load_networks(db, body.network_ids, user)
    record_paths = [net.record_path for net in networks]

    return await queue_task(
        get_statistics_flow,
        owner=user,
        db=db,
        label=f"Statistics: {body.statistic}",
        record_paths=record_paths,
        statistic=body.statistic,
        parameters=body.parameters,
    )


@router.post("/batch", dependencies=[Depends(rate_limit_expensive)])
async def get_statistics_batch(
    body: BatchStatisticsParams,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> TaskQueuedResponse:
    """Get several statistics in one task, keyed by the caller's spec keys.

    A report mounts a dozen blocks at once; this is what keeps that one task
    and one network load instead of a dozen of each.
    """
    networks = load_networks(db, body.network_ids, user)
    record_paths = [net.record_path for net in networks]

    return await queue_task(
        get_statistics_batch_flow,
        owner=user,
        db=db,
        label=f"Statistics ({len(body.specs)})",
        record_paths=record_paths,
        specs=[spec.model_dump() for spec in body.specs],
    )
