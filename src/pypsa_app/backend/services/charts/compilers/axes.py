"""Axes, grid, legend and tooltip shared by the cartesian compilers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.spec import MAX_HEIGHT, MIN_HEIGHT

# Past this many categories, or with a label this long, bars go horizontal.
HORIZONTAL_ABOVE = 6
LONG_LABEL = 18
BAR_MAX_WIDTH = 40
# `containLabel` reserves room for tick labels, not for a value axis' name
# running along it, so a chart with a vertical value axis gets this margin.
AXIS_NAME_MARGIN = 44
TOTAL = "total"

_AXIS_LABEL: dict[str, Any] = {"hideOverlap": True}
_GRID: dict[str, Any] = {
    "left": 8,
    "right": 24,
    "top": 24,
    "bottom": 8,
    "containLabel": True,
}
LEGEND: dict[str, Any] = {
    "icon": "roundRect",
    "itemWidth": 12,
    "itemHeight": 12,
    "itemGap": 14,
    "bottom": 0,
    "left": 0,
    "type": "plain",
}
BAR_TOOLTIP: dict[str, Any] = {"trigger": "axis", "axisPointer": {"type": "shadow"}}
LINE_TOOLTIP: dict[str, Any] = {
    "trigger": "axis",
    "axisPointer": {"type": "cross", "animation": False},
}


@dataclass(frozen=True)
class Drawn:
    """A compiled chart: its option and its height in pixels."""

    option: dict[str, Any]
    height: int


def clamp_height(px: float) -> int:
    """`px` limited to the heights a chart may take."""
    return int(min(MAX_HEIGHT, max(MIN_HEIGHT, round(px))))


def goes_horizontal(categories: list[str]) -> bool:
    """Whether crowded or long category labels call for horizontal bars."""
    return len(categories) > HORIZONTAL_ABOVE or any(
        len(c) > LONG_LABEL for c in categories
    )


def grid(*, horizontal: bool) -> dict[str, Any]:
    """The grid, with room for the value axis' name on the side it runs along."""
    if horizontal:
        return {**_GRID, "bottom": AXIS_NAME_MARGIN}
    return {**_GRID, "left": AXIS_NAME_MARGIN}


def value_axis(unit: str | None, *, horizontal: bool = False) -> dict[str, Any]:
    """A value axis with the unit along its middle."""
    return {
        "type": "value",
        "name": unit or "",
        "nameLocation": "middle",
        "nameGap": 26 if horizontal else 40,
        "splitLine": {"lineStyle": {"opacity": 0.4}},
    }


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
