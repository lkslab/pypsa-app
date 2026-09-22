"""Shared HTTP-shape helper for the plot registry's render routes.

Both the public route (`api/routes/plots.py`) and the agent back channel
(`api/routes/agent/backchannel/plots.py`) turn a service `RenderResult` into
the same `PlotRenderResponse` shape; this is the one place that does it, so
routes never import from each other.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.plots import (
    PlotFrameDefaults,
    PlotFramePayload,
    PlotRenderResponse,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID


def to_render_response(
    result: Mapping[str, Any], network_id: UUID
) -> PlotRenderResponse:
    """A service `RenderResult` plus the network id the route already knows."""
    return PlotRenderResponse(
        kind=result["kind"],
        network_id=network_id,
        chart=result["chart"],
        params=result["params"],
        option=result["option"],
        frame=PlotFramePayload(**result["frame"]),
        frame_defaults=PlotFrameDefaults(**result["frame_defaults"]),
    )
