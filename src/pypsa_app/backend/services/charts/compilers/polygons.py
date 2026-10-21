"""Polygons of an input layer on a land outline, at any window.

The outline (the run's country shapes) is a `geo` component the client themes
as land; the layer's polygons are `map` series over their own registered
GeoJSON, one series per category so the legend lists the kinds, or one series
under a `visualMap` when the layer is shaded by a value. Every coordinate
system gets the same `boundingCoords`, `aspectScale` and box, so they coincide.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import (
    LEGEND,
    Drawn,
    clamp_height,
)

__all__ = ["Layer", "Window", "polygons"]

# The chat card's plot width in px; the height follows the window's aspect,
# up to a cap: a tall window takes margins at the sides rather than the page.
_WIDTH = 704
_MAX_HEIGHT = 560
_PAD = 8
# Room under the map for the continuous colour bar of a shaded layer.
_BAR_ROOM = 44
_FEATURES = "FeatureCollection"


@dataclass(frozen=True)
class Window:
    """A lon/lat frame in degrees: west, south, east, north."""

    west: float
    south: float
    east: float
    north: float

    @property
    def aspect_scale(self) -> float:
        """Degrees of longitude shrink with latitude; ECharts' default (0.75)
        fits 41 N, so a window takes the cosine of its own middle latitude."""
        return round(math.cos(math.radians((self.south + self.north) / 2)), 4)

    @property
    def bounding(self) -> list[list[float]]:
        """ECharts `boundingCoords`: top-left then bottom-right."""
        return [
            [round(self.west, 4), round(self.north, 4)],
            [round(self.east, 4), round(self.south, 4)],
        ]

    def height(self, extra: int = 0) -> int:
        """The card height that shows the window at the chat width, plus `extra`."""
        width = max(self.east - self.west, 1e-6) * self.aspect_scale
        fit = _WIDTH * (self.north - self.south) / width
        return clamp_height(min(_MAX_HEIGHT, fit) + extra)


@dataclass(frozen=True)
class Layer:
    """One drawable group of polygons: a category, or the whole shaded layer.

    `features` are GeoJSON features whose `properties.name` is unique and is
    the data item's `name`; `values` aligns with them. A hollow layer is drawn
    as a dashed outline without fill: what the run reads but does not count.
    """

    name: str
    features: list[dict[str, Any]]
    values: list[float | None]
    color_key: dict[str, str] | None = None
    hollow: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _frame(window: Window, bottom: int = _PAD) -> dict[str, Any]:
    return {
        "roam": False,
        "boundingCoords": window.bounding,
        "aspectScale": window.aspect_scale,
        "left": _PAD,
        "right": _PAD,
        "top": _PAD,
        "bottom": bottom,
        "emphasis": {"disabled": True},
        "select": {"disabled": True},
    }


def _collection(features: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": _FEATURES, "features": features}


def polygons(
    layers: list[Layer],
    outline: list[dict[str, Any]],
    regions: list[dict[str, Any]] | None,
    window: Window,
    *,
    unit: str | None,
    shaded: bool,
    backdrop: list[dict[str, Any]] | None = None,
) -> tuple[Drawn, dict[str, Any]]:
    """The layers over `outline` inside `window`, and the maps to carry.

    `shaded` draws the single layer under a sequential `visualMap` of its
    values; otherwise each layer is a legend entry coloured by its `color_key`.
    `regions`, when given, are drawn as borders only beneath the layers.
    `backdrop` is land beyond the run's own shapes (the bundled Europe
    outline), drawn without borders beneath the outline.
    """
    maps: dict[str, Any] = {"outline": _collection(outline)}
    bottom = _BAR_ROOM if shaded else _PAD
    geo: list[dict[str, Any]] = []
    if backdrop:
        maps["backdrop"] = _collection(backdrop)
        geo.append(
            {
                "map": "backdrop",
                "silent": True,
                "itemStyle": {"borderWidth": 0},
                **_frame(window, bottom),
            }
        )
    geo.append({"map": "outline", "silent": True, **_frame(window, bottom)})
    if regions is not None:
        maps["regions"] = _collection(regions)
        geo.append(
            {
                "map": "regions",
                "silent": True,
                "itemStyle": {"areaColor": "transparent", "borderWidth": 0.6},
                **_frame(window, bottom),
            }
        )
    series: list[dict[str, Any]] = []
    suffix = f" {unit}" if unit else ""
    for layer in layers:
        key = f"layer:{layer.name}"
        maps[key] = _collection(layer.features)
        item_style: dict[str, Any] = {"borderWidth": 0.5}
        hollow_tip: dict[str, Any] = {}
        if layer.hollow:
            # a faint hairline: what the run reads but does not count stays legible
            # without texturing the map; its hover names no amount
            item_style = {
                "areaColor": "rgba(0,0,0,0)",
                "borderWidth": 0.5,
                "opacity": 0.6,
            }
            hollow_tip = {"tooltip": {"formatter": "{b}: not counted by the run"}}
        entry: dict[str, Any] = {
            "type": "map",
            "map": key,
            "name": layer.name,
            "nameProperty": "name",
            "label": {"show": False},
            "itemStyle": item_style,
            "data": [
                {"name": str(f["properties"]["name"]), "value": v}
                for f, v in zip(layer.features, layer.values, strict=True)
            ],
            **_frame(window, bottom),
            **hollow_tip,
            **layer.extra,
        }
        if layer.color_key is not None:
            entry["colorKey"] = layer.color_key
        series.append(entry)
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b} · {a}: {c}" + suffix},
        "geo": geo,
        "series": series,
    }
    if shaded:
        values = [v for layer in layers for v in layer.values if v is not None]
        low = min(values, default=0.0)
        option["visualMap"] = {
            "type": "continuous",
            # from zero when nothing is negative, so the lowest class still shows a tint
            "min": min(low, 0.0) if low > 0 else low,
            "max": max(values, default=1.0),
            "calculable": True,
            "orient": "horizontal",
            "left": _PAD,
            "bottom": _PAD,
            "seriesIndex": list(range(len(series))),
            "colorKey": {"dimension": "value", "value": "sequential"},
            **({"unit": unit} if unit else {}),
        }
    else:
        option["legend"] = {**LEGEND, "data": [layer.name for layer in layers]}
    return Drawn(option, window.height(bottom - _PAD)), maps
