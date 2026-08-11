import logging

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
    get_statistics_batch_task,
    get_statistics_task,
    queue_task,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/", response_model=TaskQueuedResponse)
@get_limiter().limit(settings.ratelimit_expensive)
def get_statistics(
    request: Request,
    response: Response,
    body: StatisticsParams,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.NETWORKS_VIEW)),
) -> TaskQueuedResponse:
    """Get raw statistics data without plotting"""
    networks = load_networks(db, body.network_ids, user)
    file_paths = [net.file_path for net in networks]

    return queue_task(
        get_statistics_task,
        owner=user,
        db=db,
        file_paths=file_paths,
        statistic=body.statistic,
        parameters=body.parameters,
    )


@router.post("/batch", response_model=TaskQueuedResponse)
@get_limiter().limit(settings.ratelimit_expensive)
def get_statistics_batch(
    request: Request,
    response: Response,
    body: BatchStatisticsParams,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.NETWORKS_VIEW)),
) -> TaskQueuedResponse:
    """Get several statistics in one task, keyed by the caller's spec keys.

    A report mounts a dozen blocks at once; this is what keeps that one task
    and one network load instead of a dozen of each.
    """
    networks = load_networks(db, body.network_ids, user)
    file_paths = [net.file_path for net in networks]

    return queue_task(
        get_statistics_batch_task,
        owner=user,
        db=db,
        file_paths=file_paths,
        specs=[spec.model_dump() for spec in body.specs],
    )
