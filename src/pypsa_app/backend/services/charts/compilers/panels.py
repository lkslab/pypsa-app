"""A side panel beside a map: a small cartesian chart right of the map's window.

The map keeps its frame in px (`polygons`); a panel widens the frame's right
edge by its own width and draws in the room that frees, so the client's card
height (plot width x `windowAspect`) still fits the window exactly. The panel
keeps its own height (a row per bar) from the top of the map. On a card too
narrow for both, or a map lower than the panel, the client moves the panel
under the map (`fitSidePanel`, which reads the `panel` hint left on the
option).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from pypsa_app.backend.services.charts.compilers.axes import (
    BAR_MAX_WIDTH,
    category_axis,
    value_axis,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key

__all__ = ["PANEL_WIDTH", "SidePanel", "attach_panel", "bar_panel"]

PANEL_WIDTH: Final = 240
# Between the map's window and the panel: room for a place label at the
# window's edge, which the map does not clip.
_GAP: Final = 24
# Under this many px of map the client stacks the panel under it.
_MIN_MAP: Final = 420
# The panel's title line, and the value axis (ticks and unit) under the bars.
_TITLE_PX: Final = 28
_AXIS_NAME_PX: Final = 44
_BAR_PX: Final = 22
# Right of the longest bar: its printed value.
_LABEL_ROOM: Final = 36
# The room a stacked panel keeps between the bottom of the map and its title.
_STACK_GAP: Final = 12


@dataclass(frozen=True)
class SidePanel:
    """One panel: its title and its axes and series (one grid's worth)."""

    title: str
    x_axis: dict[str, Any]
    y_axis: dict[str, Any]
    series: list[dict[str, Any]]
    plot_px: int
    """The px its bars take."""
    replaces_legend: bool = False
    """Whether it names and colours every entry of the map's legend, which
    then goes."""

    @property
    def height(self) -> int:
        """The px it takes, title and value axis included."""
        return _TITLE_PX + self.plot_px + _AXIS_NAME_PX


def bar_panel(
    title: str,
    items: list[tuple[str, float, str]],
    *,
    dimension: str,
    unit: str,
    replaces_legend: bool = False,
) -> SidePanel:
    """Horizontal bars, one per `(key, value, tip)` in the given order (the
    first on top), each coloured by its key in `dimension` as the map's own
    marks are, the value printed at the bar's end."""
    keys = [key for key, _, _ in items]
    series = {
        "type": "bar",
        "name": title,
        "barMaxWidth": BAR_MAX_WIDTH,
        "colorKey": color_key(dimension, dimension),
        "colorBy": "data",
        "data": [
            {
                "name": key,
                "value": value,
                "colorKey": color_key(dimension, key),
                "label": {
                    "show": True,
                    "position": "right",
                    "formatter": _amount(value),
                },
                "tooltip": {"formatter": tip},
            }
            for key, value, tip in items
        ],
        "tooltip": {"trigger": "item"},
    }
    return SidePanel(
        title=title,
        x_axis=value_axis(unit, horizontal=True),
        y_axis=category_axis(keys, horizontal=True),
        series=[series],
        plot_px=_BAR_PX * max(len(items), 2),
        replaces_legend=replaces_legend,
    )


def _amount(value: float) -> str:
    if 0 < abs(value) < 0.05:  # noqa: PLR2004 - would print as 0.0
        return "<0.1"
    return f"{value:,.0f}" if abs(value) >= 10 else f"{value:,.1f}"  # noqa: PLR2004


def attach_panel(option: dict[str, Any], panel: SidePanel) -> None:
    """Draw `panel` right of the map in `option` (a `polygons` option, changed
    in place): the frame, every geo and map series and the credit line give
    up the panel's width; the panel takes one grid with its axes and series."""
    shift = PANEL_WIDTH + _GAP
    frame = option["frame"]
    edge = frame["right"]  # the panel keeps the map's own right pad
    frame["right"] += shift
    for box in _boxes(option):
        box["right"] = box.get("right", 0) + shift
    for item in option.get("graphic", []):
        if item.get("role") == "credit":
            item["right"] += shift
    option["grid"] = [
        {
            "right": edge + _LABEL_ROOM,
            "width": PANEL_WIDTH - _LABEL_ROOM,
            "top": frame["top"] + _TITLE_PX,
            "height": panel.plot_px,
            "containLabel": True,
        }
    ]
    if panel.replaces_legend:
        option.pop("legend", None)
    option["xAxis"] = [{**panel.x_axis, "gridIndex": 0}]
    option["yAxis"] = [{**panel.y_axis, "gridIndex": 0}]
    for item in panel.series:
        option["series"].append({**item, "xAxisIndex": 0, "yAxisIndex": 0})
    option["title"] = [
        {
            "text": panel.title,
            "role": "panelTitle",
            "right": edge,
            "top": frame["top"],
            "textStyle": {"fontSize": 13, "fontWeight": 500},
        }
    ]
    option["panel"] = {
        "width": PANEL_WIDTH,
        "gap": _GAP,
        "height": panel.height + _STACK_GAP,
        "sideHeight": panel.height,
        "plotPx": panel.plot_px,
        "minMap": _MIN_MAP,
        "titlePx": _TITLE_PX,
        "labelRoom": _LABEL_ROOM,
    }


def _boxes(option: dict[str, Any]) -> list[dict[str, Any]]:
    """The geo components and the map series that frame their own box."""
    geo = option.get("geo", [])
    geos = geo if isinstance(geo, list) else [geo]
    maps = [s for s in option.get("series", []) if s.get("type") == "map"]
    return [*geos, *maps]
