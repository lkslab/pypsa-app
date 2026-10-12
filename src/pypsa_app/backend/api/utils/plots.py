"""Shared HTTP-shape helper for the plot registry's render routes.

The render and batch routes (`api/routes/plots.py`) turn a service
`RenderResult` into the same `PlotRender` shape; this is the one place that
does it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.plots import (
    PlotFrameDefaults,
    PlotFramePayload,
    PlotRender,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


def to_render_response(result: Mapping[str, Any], network: str) -> PlotRender:
    """A service `RenderResult` plus the network path the route already knows."""
    return PlotRender(
        kind=result["kind"],
        network=network,
        chart=result["chart"],
        params=result["params"],
        option=result["option"],
        frame=PlotFramePayload(**result["frame"]),
        frame_defaults=PlotFrameDefaults(**result["frame_defaults"]),
    )
