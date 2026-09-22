"""Agent plot discovery and render, over the same registry the public route
uses (`api/routes/plots.py`).

Unlike the public route, the network lookup here pre-checks project
membership and `record_missing` up front (matching `backchannel.networks`'s
query route), so a network the caller cannot reach and a network whose
record has gone from disk both 404 identically as "Network not found"
without ever reaching `render_plot`.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.utils.plots import to_render_response
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.plots import (
    AgentPlotRenderResponse,
    PlotKindInfo,
    PlotKindsResponse,
    PlotRenderRequest,
)
from pypsa_app.backend.services.plots.service import (
    kind_infos,
    plot_directive,
    render_plot,
)

router = APIRouter()


@router.get("/plots/kinds")
def list_agent_plot_kinds() -> PlotKindsResponse:
    """Every registered plot kind, exactly as the public discovery route lists it."""
    return PlotKindsResponse(kinds=[PlotKindInfo(**info) for info in kind_infos()])


@router.post("/plots/render")
def render_agent_plot(
    body: PlotRenderRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentPlotRenderResponse:
    """Render one chart for a network in the turn's project.

    The response is what the model sees: the frame rows are the numbers it
    may quote, and `directive` is the `::plot{...}` text it can paste
    verbatim into a chat message or a report.
    """
    network = db.get(Network, body.network_id)
    if (
        network is None
        or network.project_id != context.project.id
        or network.record_missing
    ):
        raise HTTPException(404, "Network not found")

    result = render_plot(Path(network.record_path), body.kind, body.params)
    base = to_render_response(result, body.network_id)
    return AgentPlotRenderResponse(
        # dict(base), not base.model_dump(): the fields are already validated
        # model instances, so this widening skips a redundant O(rows)
        # re-validation of the frame payload.
        **dict(base),
        directive=plot_directive(result["kind"], body.network_id, result["params"]),
    )
