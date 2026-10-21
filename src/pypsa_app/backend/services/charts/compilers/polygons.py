"""Polygons of an input layer on a land outline, at any window.

The outline (the run's country shapes) is a `geo` component the client themes
as land; the layer's polygons are `map` series over their own registered
GeoJSON, one series per category so the legend lists the kinds, or one series
under a `visualMap` when the layer is shaded by a value. Every coordinate
system gets the same `boundingCoords`, `aspectScale` and box, so they coincide.

With a `MapContext` the window itself is the land, and the context's areas
(water, forest, built-up land), lines (rivers, roads, rail, borders) and towns
are drawn beneath and above the layer as silent series. Each carries a
`mapRole` naming the client's `map` theme token that colours it; widths and
dashes are set here, colours never.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import shapely

from pypsa_app.backend.services.charts.compilers.axes import (
    LEGEND,
    Drawn,
    clamp_height,
)

__all__ = [
    "AREA_ROLES",
    "LINE_ROLES",
    "Ground",
    "Layer",
    "MapContext",
    "Place",
    "Window",
    "polygons",
]

# The chat card's plot width in px; the height follows the window's aspect,
# up to a cap: a tall window takes margins at the sides rather than the page.
_WIDTH = 704
_MAX_HEIGHT = 560
_PAD = 8
# Room under the map for the continuous colour bar of a shaded layer.
_BAR_ROOM = 40
_FEATURES = "FeatureCollection"

# Drawing order, bottom to top: the areas, the lines, then the data layers.
AREA_ROLES: tuple[str, ...] = ("water", "forest", "builtUp")
LINE_ROLES: tuple[str, ...] = (
    "river",
    "trunk",
    "motorway",
    "rail",
    "coast",
    "stateBorder",
    "countryBorder",
)
# (role, the context line it draws, its stroke): a cased road is two series,
# the casing first in the page colour, the road over it.
_LINE_SERIES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("river", "river", {"width": 0.9}),
    ("trunkCasing", "trunk", {"width": 1.6, "opacity": 0.7}),
    ("trunk", "trunk", {"width": 0.7}),
    ("motorwayCasing", "motorway", {"width": 2.4, "opacity": 0.8}),
    ("motorway", "motorway", {"width": 1.1}),
    ("rail", "rail", {"width": 0.6, "type": [3, 2]}),
    # borders run solid: a dash reads as a railway or a planned road; the
    # coast is drawn as one, since the borders stop at the shore
    ("coast", "coast", {"width": 0.8}),
    ("stateBorder", "stateBorder", {"width": 0.7}),
    ("countryBorder", "countryBorder", {"width": 1.1}),
)
_Z_AREA = 1
_Z_LINE = 2
_Z_LAYER = 3
# the coast and the borders stay legible over the data, under the towns
_Z_BORDER = 4
_Z_PLACE = 5
_OVER_LAYERS = frozenset({"coast", "stateBorder", "countryBorder"})
# How much heavier the coast and borders run per context zoom: a region's
# borders are its story, a continent's a hairline between many.
_BORDER_WEIGHT_AT: dict[int, float] = {5: 1.0, 7: 1.25, 9: 1.6}
# The data polygons let the context show through, so a map of sites stays a map;
# a hollow one is only its outline, so that is drawn a full pixel wide.
_LAYER_OPACITY = 0.72
_HOLLOW_BORDER = 1.0
_MAJOR_CITY_RANK = 4
# Per place tier: the dot's size, the label's size and weight, and how far
# the label fades, so a capital reads before a town.
_PLACE_STYLES: dict[int, tuple[float, float, int, float]] = {
    0: (6.0, 12.0, 700, 1.0),
    1: (5.0, 11.0, 600, 1.0),
    2: (3.6, 10.0, 500, 0.9),
    3: (2.6, 9.0, 400, 0.72),
}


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

    @property
    def width(self) -> float:
        return self.east - self.west

    @property
    def aspect(self) -> float:
        """The plot's height over its width when the window fills it."""
        width = max(self.width, 1e-6) * self.aspect_scale
        return round((self.north - self.south) / width, 4)

    def height(self, extra: int = 0) -> int:
        """The card height that shows the window at the chat width, plus `extra`:
        the fallback for a client that has not measured its width."""
        fit = (_WIDTH - 2 * _PAD) * self.aspect + 2 * _PAD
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


@dataclass(frozen=True)
class Ground:
    """What the layers stand on without a map context: the run's `outline`
    (its country shapes), its model `regions` drawn as borders only when
    given, and the `backdrop` of land beyond the run's shapes (the bundled
    Europe outline) drawn without borders beneath the outline."""

    outline: list[dict[str, Any]]
    regions: list[dict[str, Any]] | None = None
    backdrop: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class Place:
    """A town to label: its name, position, and its standing (a city or a
    town, its OSM rank with 1 the most important, a country's capital)."""

    name: str
    lon: float
    lat: float
    city: bool = False
    rank: int | None = None
    capital: bool = False

    @property
    def tier(self) -> int:
        """0 a capital, 1 a major city, 2 a city, 3 a town: what the label weighs."""
        if self.capital:
            return 0
        if self.city:
            return 1 if self.rank is not None and self.rank <= _MAJOR_CITY_RANK else 2
        return 3

    def order(self) -> tuple[int, int, str]:
        return (self.tier, self.rank if self.rank is not None else 99, self.name)


@dataclass(frozen=True)
class MapContext:
    """The map context of a window, ready to draw.

    `areas` holds one GeoJSON geometry per `AREA_ROLES` entry present, `lines`
    the polylines (lon/lat pairs) per `LINE_ROLES` entry present, `places` the
    towns to label. `zoom` and `tiles` say what it was read from.
    """

    zoom: int
    tiles: int
    areas: dict[str, dict[str, Any]]
    lines: dict[str, list[list[list[float]]]]
    places: list[Place]


def _amount(value: float, unit: str | None) -> str:
    """A colour bar's end label: the number with a thousands separator, its
    unit after it; a decimal only below ten."""
    whole = value == 0 or abs(value) >= 10  # noqa: PLR2004
    text = f"{value:,.0f}" if whole else f"{value:,.1f}"
    return f"{text} {unit}" if unit else text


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


def _silent(role: str) -> dict[str, Any]:
    """What every context series shares: no pointer, no legend, no palette."""
    return {
        "name": role,
        "mapRole": role,
        "silent": True,
        "tooltip": {"show": False},
        "legendHoverLink": False,
    }


def _land(window: Window) -> list[dict[str, Any]]:
    geometry = shapely.box(window.west, window.south, window.east, window.north)
    return [
        {
            "type": "Feature",
            "properties": {"name": "land"},
            "geometry": shapely.geometry.mapping(geometry),
        }
    ]


def _context_series(
    context: MapContext, frame: dict[str, Any], maps: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The context's series beneath the data layers, and the places above them."""
    under: list[dict[str, Any]] = []
    for role in AREA_ROLES:
        geometry = context.areas.get(role)
        if geometry is None:
            continue
        key = f"osm:{role}"
        maps[key] = _collection(
            [{"type": "Feature", "properties": {"name": role}, "geometry": geometry}]
        )
        under.append(
            {
                "type": "map",
                "map": key,
                "nameProperty": "name",
                "label": {"show": False},
                "itemStyle": {"borderWidth": 0},
                "data": [],
                "z": _Z_AREA,
                **_silent(role),
                **frame,
            }
        )
    weight = _BORDER_WEIGHT_AT[
        max((z for z in _BORDER_WEIGHT_AT if z <= context.zoom), default=5)
    ]
    for role, line, stroke in _LINE_SERIES:
        coords = context.lines.get(line)
        if not coords:
            continue
        width = stroke["width"] * (weight if role in _OVER_LAYERS else 1.0)
        under.append(
            {
                "type": "lines",
                "coordinateSystem": "geo",
                "polyline": True,
                # ECharts draws lines at half opacity unless told otherwise
                "lineStyle": {"opacity": 1, **stroke, "width": round(width, 2)},
                "data": [{"coords": c} for c in coords],
                "z": _Z_BORDER if role in _OVER_LAYERS else _Z_LINE,
                **_silent(role),
            }
        )
    over: list[dict[str, Any]] = []
    if context.places:
        over.append(
            {
                "type": "scatter",
                "coordinateSystem": "geo",
                "itemStyle": {"borderWidth": 1},
                "label": {
                    "show": True,
                    "position": "right",
                    "distance": 4,
                    "textBorderWidth": 2.5,
                    "formatter": "{b}",
                },
                "labelLayout": {"hideOverlap": True},
                # the weightiest first: overlap hiding keeps the capital over the town
                "data": [
                    _place_item(p) for p in sorted(context.places, key=Place.order)
                ],
                "z": _Z_PLACE,
                **_silent("place"),
            }
        )
    return under, over


def _place_item(place: Place) -> dict[str, Any]:
    size, font, weight, fade = _PLACE_STYLES[place.tier]
    return {
        "name": place.name,
        "value": [round(place.lon, 4), round(place.lat, 4)],
        "symbolSize": size,
        "itemStyle": {"opacity": fade},
        "label": {"fontSize": font, "fontWeight": weight, "opacity": fade},
    }


def polygons(
    layers: list[Layer],
    ground: Ground,
    window: Window,
    *,
    unit: str | None,
    shaded: bool,
    context: MapContext | None = None,
) -> tuple[Drawn, dict[str, Any]]:
    """The layers on `ground` inside `window`, and the maps to carry.

    `shaded` draws the single layer under a sequential `visualMap` of its
    values; otherwise each layer is a legend entry coloured by its `color_key`.
    With `context` the whole window is land and the ground's outline and
    backdrop give way to the context's own coast, borders and areas; its
    regions stay.
    """
    maps: dict[str, Any] = {}
    bottom = _BAR_ROOM if shaded else _PAD
    frame = _frame(window, bottom)
    geo: list[dict[str, Any]] = []
    if context is not None:
        maps["land"] = _collection(_land(window))
        geo.append(
            {
                "map": "land",
                "silent": True,
                "mapRole": "land",
                "itemStyle": {"borderWidth": 0},
                **frame,
            }
        )
    else:
        maps["outline"] = _collection(ground.outline)
        if ground.backdrop:
            maps["backdrop"] = _collection(ground.backdrop)
            geo.append(
                {
                    "map": "backdrop",
                    "silent": True,
                    "itemStyle": {"borderWidth": 0},
                    **frame,
                }
            )
        geo.append({"map": "outline", "silent": True, **frame})
    if ground.regions is not None:
        maps["regions"] = _collection(ground.regions)
        geo.append(
            {
                "map": "regions",
                "silent": True,
                "itemStyle": {"areaColor": "transparent", "borderWidth": 0.8},
                **frame,
            }
        )
    under: list[dict[str, Any]] = []
    over: list[dict[str, Any]] = []
    if context is not None:
        under, over = _context_series(context, frame, maps)
    series: list[dict[str, Any]] = []
    suffix = f" {unit}" if unit else ""
    for layer in layers:
        key = f"layer:{layer.name}"
        maps[key] = _collection(layer.features)
        item_style: dict[str, Any] = {"borderWidth": 0.5, "opacity": _LAYER_OPACITY}
        hollow_tip: dict[str, Any] = {}
        if layer.hollow:
            # an outline a pixel wide: what the run reads but does not count
            # stays legible over the context without texturing the map; its
            # hover names no amount
            item_style = {
                "areaColor": "rgba(0,0,0,0)",
                "borderWidth": _HOLLOW_BORDER,
                "opacity": 0.75,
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
            "z": _Z_LAYER,
            **frame,
            **hollow_tip,
            **layer.extra,
        }
        if layer.color_key is not None:
            entry["colorKey"] = layer.color_key
        series.append(entry)
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b} · {a}: {c}" + suffix},
        "geo": geo,
        "series": [*under, *series, *over],
        # the client sizes the card from its own width, so the window keeps its
        # shape on every screen: plot height = plot width x aspect, plus the frame
        "windowAspect": window.aspect,
        "frame": {"top": _PAD, "bottom": bottom, "left": _PAD, "right": _PAD},
    }
    if shaded:
        values = [v for layer in layers for v in layer.values if v is not None]
        low = min(values, default=0.0)
        lowest = min(low, 0.0) if low > 0 else low
        highest = max(values, default=1.0)
        option["visualMap"] = {
            "type": "continuous",
            # from zero when nothing is negative, so the lowest class still shows a tint
            "min": lowest,
            "max": highest,
            # a plain strip with its ends labelled beside it: a range handle
            # would hang its labels over the map's bottom edge
            "calculable": False,
            "text": [_amount(highest, unit), _amount(lowest, unit)],
            "orient": "horizontal",
            "left": _PAD,
            "bottom": _PAD,
            "itemWidth": 12,
            "itemHeight": 220,
            "textGap": 8,
            "textStyle": {"fontSize": 11},
            # the data layers only: the context keeps its own colours
            "seriesIndex": [len(under) + i for i in range(len(series))],
            "colorKey": {"dimension": "value", "value": "sequential"},
            **({"unit": unit} if unit else {}),
        }
    else:
        option["legend"] = {**LEGEND, "data": [layer.name for layer in layers]}
    return Drawn(option, window.height(bottom - _PAD)), maps
