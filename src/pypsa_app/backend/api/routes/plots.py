"""The plot registry's two synchronous routes: discovery and render.

Both HTTP-only concerns - the registry lookup, param validation and the
actual compute all live in `services.plots`.
"""

import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, viewable_network
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.plots import (
    PlotFrameDefaults,
    PlotFramePayload,
    PlotKindInfo,
    PlotKindsResponse,
    PlotRenderRequest,
    PlotRenderResponse,
)
from pypsa_app.backend.services.plots.service import kind_infos, render_plot

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/kinds")
def get_plot_kinds() -> PlotKindsResponse:
    """Every registered plot kind, with its own param fields."""
    return PlotKindsResponse(kinds=[PlotKindInfo(**info) for info in kind_infos()])


@router.post("/render", dependencies=[Depends(rate_limit_expensive)])
def post_plot_render(
    body: PlotRenderRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> PlotRenderResponse:
    """Render one chart for one network, computed fresh from its record."""
    network = viewable_network(db, user, body.network_id)
    if network is None:
        raise HTTPException(404, "Network not found")
    if network.record_missing:
        raise HTTPException(404, "Network record not found")

    result = render_plot(Path(network.record_path), body.kind, body.params)
    return PlotRenderResponse(
        kind=result["kind"],
        network_id=body.network_id,
        chart=result["chart"],
        params=result["params"],
        option=result["option"],
        frame=PlotFramePayload(**result["frame"]),
        frame_defaults=PlotFrameDefaults(**result["frame_defaults"]),
    )
