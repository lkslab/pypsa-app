import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_networks, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.ratelimit import get_limiter
from pypsa_app.backend.schemas.statistics import (
    BatchStatisticsParams,
    StatisticsParams,
)
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import (
    get_statistics_batch_flow,
    get_statistics_flow,
    queue_task,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/")
@get_limiter().limit(settings.ratelimit_expensive)
async def get_statistics(
    request: Request,  # noqa: ARG001 slowapi rate limiter needs request/response
    response: Response,  # noqa: ARG001 slowapi rate limiter needs request/response
    body: StatisticsParams,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
) -> TaskQueuedResponse:
    """Get raw statistics data without plotting"""
    networks = load_networks(db, body.network_ids, user)
    file_paths = [net.file_path for net in networks]

    return await queue_task(
        get_statistics_flow,
        owner=user,
        db=db,
        file_paths=file_paths,
        statistic=body.statistic,
        parameters=body.parameters,
    )


@router.post("/batch")
@get_limiter().limit(settings.ratelimit_expensive)
async def get_statistics_batch(
    request: Request,  # noqa: ARG001 slowapi rate limiter needs request/response
    response: Response,  # noqa: ARG001 slowapi rate limiter needs request/response
    body: BatchStatisticsParams,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
) -> TaskQueuedResponse:
    """Get several statistics in one task, keyed by the caller's spec keys.

    A report mounts a dozen blocks at once; this is what keeps that one task
    and one network load instead of a dozen of each.
    """
    networks = load_networks(db, body.network_ids, user)
    file_paths = [net.file_path for net in networks]

    return await queue_task(
        get_statistics_batch_flow,
        owner=user,
        db=db,
        file_paths=file_paths,
        specs=[spec.model_dump() for spec in body.specs],
    )
