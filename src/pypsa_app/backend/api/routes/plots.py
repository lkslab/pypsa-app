import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_networks, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.ratelimit import get_limiter
from pypsa_app.backend.schemas.plot import ExploreRequest, PlotParams
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import get_explore_flow, get_plot_flow, queue_task

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/generate")
@get_limiter().limit(settings.ratelimit_expensive)
async def generate_plot(
    request: Request,  # noqa: ARG001 slowapi rate limiter needs request/response
    response: Response,  # noqa: ARG001 slowapi rate limiter needs request/response
    body: PlotParams,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
) -> TaskQueuedResponse:
    """Generate plot from PyPSA network or NetworkCollection statistics"""
    networks = load_networks(db, body.network_ids, user)
    file_paths = [net.file_path for net in networks]

    return await queue_task(
        get_plot_flow,
        owner=user,
        db=db,
        file_paths=file_paths,
        statistic=body.statistic,
        plot_type=body.plot_type,
        parameters=body.parameters,
    )


@router.post("/explore")
@get_limiter().limit(settings.ratelimit_expensive)
async def generate_explore(
    request: Request,  # noqa: ARG001 slowapi rate limiter needs request/response
    response: Response,  # noqa: ARG001 slowapi rate limiter needs request/response
    body: ExploreRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
) -> TaskQueuedResponse:
    """Generate interactive map from PyPSA network using n.plot.explore()"""
    networks = load_networks(db, [body.network_id], user)

    parameters: dict[str, Any] = {}
    if body.branch_components is not None:
        parameters["branch_components"] = body.branch_components
    if body.geometry:
        parameters["geometry"] = True

    return await queue_task(
        get_explore_flow,
        owner=user,
        db=db,
        file_path=networks[0].file_path,
        parameters=parameters,
    )
