"""Dispatch panels: one carrier's operation over a shared, zoomable time axis.

Every measurement is sent at the record's resolution three times over: a
solid series the client samples to the per-pixel average, and two silent
envelope series sampled to the per-pixel maximum and minimum, so a zoomed-out
view reads as average blocks with a peak band and a zoomed-in one as the raw
steps. The panels stack in one column over one slider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import (
    LINE_TOOLTIP,
    UNIT_BAND,
    Drawn,
    clamp_height,
    legend,
    time_axis,
    value_axis,
)

PANEL_PX = 180
# Room under a panel for the next one's unit band, and under the last for its
# time labels; the slider band matches the client's own layout.
GAP_PX = 28
BOTTOM_AXIS_PX = 28
SLIDER_PX = 40
# A fixed left edge on every panel, so their time axes line up whatever their
# tick labels' width.
LEFT_PX = 64
RIGHT_PX = 24
SOLID_OPACITY = 0.7
BAND_OPACITY = 0.15
CAPACITY = "capacity"


@dataclass(frozen=True)
class DispatchSeries:
    """One measurement: its legend name, colour key and `[iso, value]` points."""

    name: str
    color_key: dict[str, str]
    points: list[list[Any]]


@dataclass(frozen=True)
class DispatchPanel:
    """One panel: its unit, its measurements and the capacity it draws a line at
    (on both sides of zero when `mirrored`)."""

    unit: str | None
    series: list[DispatchSeries]
    capacity: float | None = None
    mirrored: bool = False


def dispatch_panels(panels: list[DispatchPanel]) -> Drawn:
    """`panels` stacked on one chart, one slider zooming every time axis."""
    grids: list[dict[str, Any]] = []
    x_axes: list[dict[str, Any]] = []
    y_axes: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    names: list[str] = []
    top = 0
    for i, panel in enumerate(panels):
        top += UNIT_BAND
        grids.append(
            {
                "left": LEFT_PX,
                "right": RIGHT_PX,
                "top": top,
                "height": PANEL_PX,
                "containLabel": False,
            }
        )
        x = time_axis()
        x["gridIndex"] = i
        if i < len(panels) - 1:
            x["axisLabel"] = {**x["axisLabel"], "show": False}
            x["axisTick"] = {"show": False}
        y = value_axis(panel.unit)
        y["gridIndex"] = i
        x_axes.append(x)
        y_axes.append(y)
        for n, measurement in enumerate(panel.series):
            names.append(measurement.name)
            series.extend(
                _measurement(measurement, i, _marks(panel) if n == 0 else None)
            )
        top += PANEL_PX + GAP_PX
    axes = list(range(len(panels)))
    option: dict[str, Any] = {
        "grid": grids,
        "xAxis": x_axes,
        "yAxis": y_axes,
        "tooltip": LINE_TOOLTIP,
        "axisPointer": {"link": [{"xAxisIndex": "all"}]},
        "dataZoom": [
            {"type": "slider", "xAxisIndex": axes, "bottom": 4, "height": 24},
            {"type": "inside", "xAxisIndex": axes},
        ],
        "series": series,
    }
    if len(names) > 1:
        option["legend"] = legend(names)
    return Drawn(option, clamp_height(top + BOTTOM_AXIS_PX + SLIDER_PX))


def _marks(panel: DispatchPanel) -> dict[str, Any] | None:
    if panel.capacity is None:
        return None
    levels = [panel.capacity, -panel.capacity] if panel.mirrored else [panel.capacity]
    return {
        "silent": True,
        "symbol": "none",
        "animation": False,
        "data": [
            {"yAxis": level, "name": CAPACITY, "lineStyle": {"type": "dashed"}}
            for level in levels
        ],
    }


def _measurement(
    s: DispatchSeries, axis: int, marks: dict[str, Any] | None
) -> list[dict[str, Any]]:
    base: dict[str, Any] = {
        "type": "line",
        "name": s.name,
        "showSymbol": False,
        "colorKey": s.color_key,
        "data": s.points,
        "xAxisIndex": axis,
        "yAxisIndex": axis,
    }
    solid: dict[str, Any] = {
        **base,
        "sampling": "average",
        "lineStyle": {"width": 1},
        "areaStyle": {"opacity": SOLID_OPACITY},
        "emphasis": {"focus": "series"},
        "z": 3,
    }
    if marks is not None:
        solid["markLine"] = marks
    envelope = [
        {
            **base,
            "sampling": how,
            "lineStyle": {"width": 0},
            "areaStyle": {"opacity": BAND_OPACITY},
            "silent": True,
            "tooltip": {"show": False},
            "z": 2,
        }
        for how in ("max", "min")
    ]
    return [solid, *envelope]
