"""Axes, grid, legend and tooltip shared by the cartesian compilers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pypsa_app.backend.schemas.charts import MAX_HEIGHT, MIN_HEIGHT

# Past this many categories, or with a label this long, bars go horizontal.
HORIZONTAL_ABOVE = 6
LONG_LABEL = 18
BAR_MAX_WIDTH = 40
# `containLabel` reserves room for tick labels, not for an axis title below
# them, so a chart that titles its bottom axis gets this margin.
AXIS_NAME_MARGIN = 44
# A vertical value axis names its unit horizontally above the axis, clear of
# the tick labels, so the grid keeps this much room over the plot for it.
UNIT_BAND = 36
TOTAL = "total"

_AXIS_LABEL: dict[str, Any] = {"hideOverlap": True}
_GRID: dict[str, Any] = {
    "left": 8,
    "right": 24,
    "top": 24,
    "bottom": 8,
    "containLabel": True,
}
# Where the legend sits; its swatches are the client's house style.
LEGEND: dict[str, Any] = {"bottom": 0, "left": 0, "type": "plain"}
BAR_TOOLTIP: dict[str, Any] = {"trigger": "axis", "axisPointer": {"type": "shadow"}}
# A stacked bar's hover names the segment under the pointer, not the whole stack.
STACK_TOOLTIP: dict[str, Any] = {"trigger": "item"}
LINE_TOOLTIP: dict[str, Any] = {
    "trigger": "axis",
    "axisPointer": {"type": "cross", "animation": False},
}


@dataclass(frozen=True)
class Drawn:
    """A compiled chart: its option, its height in pixels and what the compiler
    has to say about it (what it marked but could not label)."""

    option: dict[str, Any]
    height: int
    notes: list[str] = field(default_factory=list)


def clamp_height(px: float) -> int:
    """`px` limited to the heights a chart may take."""
    return int(min(MAX_HEIGHT, max(MIN_HEIGHT, round(px))))


def goes_horizontal(categories: list[str]) -> bool:
    """Whether crowded or long category labels call for horizontal bars."""
    return len(categories) > HORIZONTAL_ABOVE or any(
        len(c) > LONG_LABEL for c in categories
    )


def grid(*, horizontal: bool, x_title: bool = False) -> dict[str, Any]:
    """The grid, with room for the value axis' unit.

    A horizontal value axis titles itself below the plot; a vertical one puts
    its unit above. `x_title` also reserves the bottom title band for a
    chart whose x axis carries a title of its own.
    """
    if horizontal or x_title:
        out = {**_GRID, "bottom": AXIS_NAME_MARGIN}
    else:
        out = dict(_GRID)
    if not horizontal:
        out["top"] = UNIT_BAND
    return out


def value_axis(unit: str | None, *, horizontal: bool = False) -> dict[str, Any]:
    """A value axis; the unit sits below a horizontal one, above a vertical one.

    Above, left-aligned at the axis line, it can never paint over the widest
    tick label the way a rotated title along the axis did.
    """
    axis: dict[str, Any] = {"type": "value", "name": unit or ""}
    if horizontal:
        axis.update({"nameLocation": "middle", "nameGap": 26})
    else:
        axis.update(
            {"nameLocation": "end", "nameGap": 12, "nameTextStyle": {"align": "left"}}
        )
    return axis


def category_axis(categories: list[str], *, horizontal: bool) -> dict[str, Any]:
    """A category axis; horizontal lists the first category at the top."""
    axis: dict[str, Any] = {
        "type": "category",
        "data": categories,
        "axisTick": {"alignWithLabel": True},
    }
    if horizontal:
        axis["inverse"] = True
        axis["axisLabel"] = {**_AXIS_LABEL}
        return axis
    slot = max(56, min(150, 640 // max(1, len(categories)) - 10))
    axis["axisLabel"] = {
        "interval": 0,
        "width": slot,
        "overflow": "break",
        "lineHeight": 14,
    }
    return axis


def time_axis() -> dict[str, Any]:
    """A time axis whose labels say only what the zoom level needs."""
    return {
        "type": "time",
        "boundaryGap": False,
        "axisLabel": {
            **_AXIS_LABEL,
            "showMinLabel": False,
            "showMaxLabel": False,
            "formatter": {
                "year": "{yyyy}",
                "month": "{MMM}",
                "day": "{d} {MMM}",
                "hour": "{HH}:{mm}",
                "minute": "{HH}:{mm}",
            },
        },
    }


def legend(names: list[str]) -> dict[str, Any]:
    """The bottom legend over `names`."""
    return {**LEGEND, "data": names}
