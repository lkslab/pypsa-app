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

Overlays add the other input kinds over the same ground: `Cells` (one
rectangle per weather cell under a piecewise colour scale, drawn by the
client's `custom` cells renderer), a `Choropleth` (regions that cover the map,
each filled by its value's band, the value printed where the region has room),
a `Raster` (an image pinned to its lon/lat box), `Points` (plants,
substations: scatter groups the legend lists) and `Strokes` (grid lines with
a width per line, cased like the roads).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

import shapely

from pypsa_app.backend.services.charts.compilers.axes import (
    LEGEND,
    Drawn,
    clamp_height,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key

__all__ = [
    "AREA_ROLES",
    "LINE_ROLES",
    "Bands",
    "Cells",
    "Choropleth",
    "Ground",
    "Layer",
    "MapContext",
    "Pie",
    "Pies",
    "Place",
    "Points",
    "Raster",
    "Region",
    "SizeKey",
    "Strokes",
    "Window",
    "polygons",
    "window_ground",
]

# The chat card's plot width in px; the height follows the window's aspect,
# up to a cap: a tall window takes margins at the sides rather than the page.
_WIDTH = 704
_MAX_HEIGHT = 560
_PAD = 8
# Room under the map for the continuous colour bar of a shaded layer, and
# for the one-row band legend of a cell raster.
_BAR_ROOM = 40
_BANDS_ROOM = 48
# The credit line sits this far inside the map's lower-right corner.
_CREDIT_INSET = 4
# a size key's label width per character in px, at the client's amount size
_KEY_CHAR = 5.6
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
    # coast is a hairline a step darker than the water, the borders stop at it
    ("coast", "coast", {"width": 0.6}),
    ("stateBorder", "stateBorder", {"width": 0.6}),
    ("countryBorder", "countryBorder", {"width": 0.9}),
)
_Z_AREA = 1
_Z_LINE = 2
_Z_LAYER = 3
# the coast and the borders stay legible over the data, under the towns
_Z_BORDER = 4
_Z_PLACE = 5
# plants sit over everything, the towns included: they are the map's story
_Z_TOP = 6
_OVER_LAYERS = frozenset({"coast", "stateBorder", "countryBorder"})
# How much heavier the borders run per context zoom: a region's borders are
# its story, a continent's a hairline between many.
_WEIGHTED = frozenset({"stateBorder", "countryBorder"})
_BORDER_WEIGHT_AT: dict[int, float] = {5: 0.9, 7: 1.2, 9: 1.6}
# The data polygons let the context show through, so a map of sites stays a map;
# a hollow one is only its outline, so that is drawn a full pixel wide.
_LAYER_OPACITY = 0.72
_HOLLOW_BORDER = 1.0
# A weather cell lets a little land cover through; one with no open land fades.
_CELL_OPACITY = 0.86
_CELL_FADED = 0.3
_CELL_BORDER = 0.8
# A choropleth's regions are the data: the land cover barely shows through,
# the seams between regions run in the page colour, a hovered region's edge
# thickens in ink. A value prints where the region holds a circle of
# `_LABEL_ROOM` px plus `_LABEL_PER_CHAR` per character beyond two; over the
# fills only the capitals keep their names, and the state borders run under
# them: the regions' own seams part the land.
_REGION_OPACITY = 0.92
_REGION_HOVER = 1.6
_LABEL_SIZE = 10.5
_LABEL_ROOM = 9.0
_LABEL_PER_CHAR = 3.0
_LABEL_CHARS = 2
_CHOROPLETH_PLACE_TIER = 0
_UNDER_CHOROPLETH = frozenset({"stateBorder"})
# A grid line's casing in the page colour, around its own width.
_STROKE_CASING = 1.4
_DASH = [5, 3]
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
    Europe outline) drawn without borders beneath the outline. A `bare`
    ground draws nothing: a network without coordinates floats on the card."""

    outline: list[dict[str, Any]]
    regions: list[dict[str, Any]] | None = None
    backdrop: list[dict[str, Any]] | None = None
    bare: bool = False


def window_ground(window: Window, *, bare: bool = False) -> Ground:
    """The window itself as the ground: land when no context could be had,
    nothing at all when `bare`."""
    return Ground(outline=_land(window), bare=bare)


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
    towns to label. `zoom` and `tiles` say what it was read from, `credits`
    whom the map credits for it (their licences ask it).
    """

    zoom: int
    tiles: int
    areas: dict[str, dict[str, Any]]
    lines: dict[str, list[list[list[float]]]]
    places: list[Place]
    credits: tuple[str, ...] = ()


@dataclass(frozen=True)
class Bands:
    """A piecewise colour scale: the inner `edges` of its equal bands, the
    client ramp that colours them (`ramp:<name>`), the unit the labels carry,
    an `excluded` band below zero drawn in the `excluded` token when named,
    a `missing` band for the regions without a value (in the same token),
    what a faded cell means when some are, and the `title` the key opens with."""

    edges: list[float]
    ramp: str
    unit: str = "%"
    excluded: str | None = None
    missing: str | None = None
    faded: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class Cells:
    """Weather cells on a regular lon/lat grid: `size` degrees a side, each
    item `(lon, lat, value, faded, tip)`; `label` prints the value in the
    cell, `border` is the hairline between cells in px. One custom series
    under the bands' visualMap."""

    name: str
    size: float
    items: list[tuple[float, float, float, bool, str]]
    bands: Bands
    label: bool = False
    border: float = _CELL_BORDER


@dataclass(frozen=True)
class Region:
    """One region of a choropleth: its unique `name`, its geometry (shapely,
    fitted to the window), its value (None: drawn in the missing band), its
    tooltip, and the `label` to print when it fits ("" for none)."""

    name: str
    geometry: Any
    value: float | None
    tip: str
    label: str = ""


@dataclass(frozen=True)
class Choropleth:
    """Regions that cover the map, each filled by its value's band: one map
    series under the bands' piecewise visualMap, the regions parted by `seam`
    px of the page colour."""

    name: str
    regions: list[Region]
    bands: Bands
    seam: float = 0.7
    # how much of the land cover shows through, and the least place tier
    # (0 capitals, 1 major cities, ...) that keeps its name over the fills
    opacity: float = _REGION_OPACITY
    place_tier: int = _CHOROPLETH_PLACE_TIER


@dataclass(frozen=True)
class Raster:
    """An image pinned to a lon/lat box, one data URL per theme, and the
    legend of what it paints: `(label, map role, icon)` each, the icon an
    ECharts legend icon (`None` for the plain swatch)."""

    light: str
    dark: str
    west: float
    south: float
    east: float
    north: float
    legend: tuple[tuple[str, str, str | None], ...] = ()


@dataclass(frozen=True)
class Points:
    """A scatter group: `(lon, lat, size_px, tip)` each, coloured by its
    `color_key` (a legend entry) or a `map_role`."""

    name: str
    items: list[tuple[float, float, float, str]]
    color_key: dict[str, str] | None = None
    map_role: str | None = None
    symbol: str = "circle"
    opacity: float = 0.9
    border: float = 0.5
    over: bool = False  # drawn with the borders, above the data
    top: bool = False  # drawn over everything, the towns included


@dataclass(frozen=True)
class SizeKey:
    """The key to circles sized by an amount: reference circles `(label,
    diameter_px)` each, the largest first, under a `title`. A boxed group in
    the map's lower-left corner; the client inks it (`role`)."""

    title: str
    items: list[tuple[str, float]]


@dataclass(frozen=True)
class Pie:
    """One pie at a site: its name, position, radius in px and its slices,
    `(carrier, value)` each, coloured by the carrier."""

    name: str
    lon: float
    lat: float
    radius: float
    slices: list[tuple[str, float]]


@dataclass(frozen=True)
class Pies:
    """Pies over everything; the slice names stand in the legend in
    `legend` order. `label` names each site under its pie (a map without
    geography has no other way to say which is which)."""

    items: list[Pie]
    legend: list[str]
    label: bool = False


@dataclass(frozen=True)
class Strokes:
    """Lines of one role: `(coords, width_px, tip)` each, cased in the page
    colour (`<role>Casing`), dashed when asked."""

    role: str
    items: list[tuple[list[list[float]], float, str]]
    dashed: bool = False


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


def _credit(sources: tuple[str, ...], bottom: int) -> dict[str, Any]:
    """The map's credit line in its lower-right corner, inside the frame and
    clear of the legend under it; the client letters it (`role`)."""
    return {
        "type": "text",
        "id": "credit",
        "role": "credit",
        "right": _PAD + _CREDIT_INSET,
        "bottom": bottom + _CREDIT_INSET,
        "silent": True,
        "z": 100,
        "style": {"text": " · ".join(sources)},
    }


def _size_key(key: SizeKey, bottom: int) -> dict[str, Any]:
    """The circles side by side on one baseline, each labelled under it, in a
    box of the card ground so they read over land and sea."""
    pad, gap, line = 6.0, 8.0, 12.0
    widest = max(d for _, d in key.items)
    baseline = pad + line + 4 + widest
    children: list[dict[str, Any]] = []
    x = pad
    for label, diameter in key.items:
        column = max(diameter, _KEY_CHAR * len(label))
        middle = x + column / 2
        children.append(
            {
                "type": "circle",
                "role": "sizeKeyRing",
                "shape": {
                    "cx": round(middle, 1),
                    "cy": round(baseline - diameter / 2, 1),
                    "r": round(diameter / 2, 1),
                },
            }
        )
        children.append(
            {
                "type": "text",
                "role": "sizeKeyText",
                "x": round(middle, 1),
                "y": round(baseline + 3, 1),
                "style": {"text": label, "align": "center", "verticalAlign": "top"},
            }
        )
        x += column + gap
    width = max(x - gap + pad, 2 * pad + _KEY_CHAR * len(key.title))
    height = baseline + 3 + line + pad
    title: dict[str, Any] = {
        "type": "text",
        "role": "sizeKeyTitle",
        "x": pad,
        "y": pad,
        "style": {"text": key.title, "align": "left", "verticalAlign": "top"},
    }
    ground: dict[str, Any] = {
        "type": "rect",
        "role": "sizeKeyGround",
        "shape": {"x": 0, "y": 0, "width": round(width, 1), "height": height, "r": 3},
    }
    return {
        "type": "group",
        "id": "sizeKey",
        "role": "sizeKey",
        "left": _PAD + _CREDIT_INSET,
        "bottom": bottom + _CREDIT_INSET,
        "silent": True,
        # a group's z does not reach its children: each carries its own
        "children": [{**c, "z": 100} for c in (ground, title, *children)],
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
    context: MapContext,
    frame: dict[str, Any],
    maps: dict[str, Any],
    over_roles: frozenset[str] = _OVER_LAYERS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The context's series beneath the data layers (the `over_roles` lines
    above them), and the places above them."""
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
        width = stroke["width"] * (weight if role in _WEIGHTED else 1.0)
        under.append(
            {
                "type": "lines",
                "coordinateSystem": "geo",
                "polyline": True,
                # ECharts draws lines at half opacity unless told otherwise
                "lineStyle": {"opacity": 1, **stroke, "width": round(width, 2)},
                "data": [{"coords": c} for c in coords],
                "z": _Z_BORDER if role in over_roles else _Z_LINE,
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


def _band_label(value: float, unit: str) -> str:
    text = f"{value:,.0f}" if float(value).is_integer() else f"{value:g}"
    return f"{text}{unit}"


def _pieces(bands: Bands) -> list[dict[str, Any]]:
    edges = bands.edges
    unit = bands.unit
    pieces: list[dict[str, Any]] = []
    if bands.missing:
        # drawn at -1: the first band starts at zero, so the two never meet
        pieces.append({"lt": 0, "label": bands.missing, "mapRole": "excluded"})
    if bands.excluded:
        pieces.append({"lte": 0, "label": bands.excluded, "mapRole": "excluded"})
        first: dict[str, Any] = {
            "gt": 0,
            "lt": edges[0],
            "label": f"0–{_band_label(edges[0], unit)}",  # noqa: RUF001
        }
    else:
        first = {"lt": edges[0], "label": f"under {_band_label(edges[0], unit)}"}
        if bands.missing:
            first["gte"] = 0
    pieces.append(first)
    for low, high in pairwise(edges):
        pieces.append(
            {
                "gte": low,
                "lt": high,
                "label": f"{_band_label(low, '')}–{_band_label(high, unit)}",  # noqa: RUF001
            }
        )
    pieces.append(
        {"gte": edges[-1], "label": f"{_band_label(edges[-1], unit)} and over"}
    )
    return pieces


def _cells_series(cells: Cells, window: Window) -> dict[str, Any]:
    return {
        "type": "custom",
        "coordinateSystem": "geo",
        "customKind": "cells",
        "cellSize": cells.size,
        "cellBorder": cells.border,
        # the cells stop at the window's edge: a custom series is not clipped
        "cellWindow": [window.west, window.north, window.east, window.south],
        "name": cells.name,
        "data": [
            {
                "name": tip,
                "value": [lon, lat, value, _CELL_FADED if faded else _CELL_OPACITY],
                **({"label": f"{value:.0f}"} if cells.label and not faded else {}),
            }
            for lon, lat, value, faded, tip in cells.items
        ],
        "tooltip": {"formatter": "{b}"},
        "z": _Z_LAYER,
    }


def _bands_visual_map(
    bands: Bands, series_index: int, dimension: int | None = None
) -> dict[str, Any]:
    visual: dict[str, Any] = {
        "type": "piecewise",
        "pieces": _pieces(bands),
        **({"dimension": dimension} if dimension is not None else {}),
        "orient": "horizontal",
        "left": _PAD,
        "bottom": _PAD,
        "itemWidth": 26,
        "itemHeight": 14,
        "itemGap": 10,
        "textGap": 5,
        "textStyle": {"fontSize": 12},
        "showLabel": True,
        "selectedMode": False,
        "seriesIndex": [series_index],
        "colorKey": {"dimension": "value", "value": f"ramp:{bands.ramp}"},
    }
    if bands.faded or bands.title:
        # ECharts puts the second text before the pieces, the first after them
        visual["text"] = [bands.faded or "", bands.title or ""]
    return visual


def _px_per_degree(window: Window) -> float:
    """How many card px a degree of latitude takes (longitude scaled by the
    window's aspect), at the chat width and the height cap."""
    width = (_WIDTH - 2 * _PAD) / max(window.width * window.aspect_scale, 1e-6)
    tall = (_MAX_HEIGHT - 2 * _PAD) / max(window.north - window.south, 1e-6)
    return min(width, tall)


def _anchor(geometry: Any, window: Window) -> tuple[list[float], float]:
    """Where a region's label sits (its pole of inaccessibility, lon/lat) and
    the radius in px of the widest circle around it inside the region."""
    scale = window.aspect_scale
    squared = shapely.transform(geometry, lambda xy: xy * [scale, 1.0])
    px = _px_per_degree(window)
    circle = shapely.maximum_inscribed_circle(squared, 0.5 / px)
    (x, y), _ = shapely.get_coordinates(circle)
    return [round(float(x) / scale, 4), round(float(y), 4)], float(
        shapely.length(circle)
    ) * px


def _choropleth_series(
    choropleth: Choropleth, window: Window, frame: dict[str, Any], maps: dict[str, Any]
) -> dict[str, Any]:
    features: list[dict[str, Any]] = []
    data: list[dict[str, Any]] = []
    for region in choropleth.regions:
        centre, room = _anchor(region.geometry, window)
        features.append(
            {
                "type": "Feature",
                # ECharts centres a region's label on `cp`
                "properties": {"name": region.name, "cp": centre},
                "geometry": shapely.geometry.mapping(region.geometry),
            }
        )
        extra = max(len(region.label) - _LABEL_CHARS, 0)
        shown = bool(region.label) and room >= _LABEL_ROOM + _LABEL_PER_CHAR * extra
        item: dict[str, Any] = {
            "name": region.name,
            "value": -1 if region.value is None else region.value,
            "tooltip": {"formatter": region.tip},
        }
        if shown:
            item["label"] = {"show": True, "formatter": region.label}
            item["emphasis"] = {"label": {"show": True}}
        data.append(item)
    key = f"choropleth:{choropleth.name}"
    maps[key] = _collection(features)
    return {
        "type": "map",
        "map": key,
        "name": choropleth.name,
        "nameProperty": "name",
        **frame,
        "label": {"show": False, "fontSize": _LABEL_SIZE, "fontWeight": 600},
        "itemStyle": {"borderWidth": choropleth.seam, "opacity": choropleth.opacity},
        # the seams take the page colour (the client's `surface`)
        "regionEdge": "surface",
        "emphasis": {
            "disabled": False,
            "itemStyle": {"borderWidth": _REGION_HOVER},
            "label": {"show": False},
        },
        "selectedMode": False,
        "data": data,
        "z": _Z_LAYER,
    }


def _raster_series(raster: Raster) -> dict[str, Any]:
    return {
        "type": "custom",
        "coordinateSystem": "geo",
        "customKind": "image",
        "data": [
            {
                "value": [raster.west, raster.north, raster.east, raster.south],
                "light": raster.light,
                "dark": raster.dark,
            }
        ],
        "z": _Z_LAYER,
        **_silent("raster"),
    }


def _points_series(points: Points) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "type": "scatter",
        "coordinateSystem": "geo",
        "name": points.name,
        "symbol": points.symbol,
        "itemStyle": {"opacity": points.opacity, "borderWidth": points.border},
        "emphasis": {"scale": False},
        "data": [
            {"name": tip, "value": [lon, lat], "symbolSize": size}
            for lon, lat, size, tip in points.items
        ],
        "tooltip": {"formatter": "{b}"},
        "z": _Z_TOP if points.top else _Z_BORDER if points.over else _Z_LAYER,
    }
    if points.map_role is not None:
        entry.update(_silent(points.map_role))
        entry["name"] = points.name
    elif points.color_key is not None:
        entry["colorKey"] = points.color_key
    return entry


def _key_series(name: str, role: str) -> dict[str, Any]:
    """An empty series that only stands in the legend, in its role's colour."""
    return {
        "type": "scatter",
        "coordinateSystem": "geo",
        "data": [],
        **_silent(role),
        "name": name,
    }


def _key_entry(name: str, icon: str | None) -> dict[str, Any]:
    return {"name": name, **({"icon": icon} if icon else {})}


def _pies_series(pies: Pies) -> list[dict[str, Any]]:
    series: list[dict[str, Any]] = [
        {
            "type": "pie",
            "name": pie.name,
            "coordinateSystem": "geo",
            "center": [round(pie.lon, 4), round(pie.lat, 4)],
            "radius": round(pie.radius, 1),
            "label": {"show": False},
            "labelLine": {"show": False},
            "emphasis": {"scale": False},
            "itemStyle": {"borderWidth": 0.6},
            "z": _Z_TOP,
            "data": [
                {"name": c, "value": v, "colorKey": color_key("carrier", c)}
                for c, v in pie.slices
            ],
        }
        for pie in pies.items
        if pie.slices
    ]
    if pies.label:
        series.append(
            {
                "type": "scatter",
                "coordinateSystem": "geo",
                "symbolSize": 0,
                "label": {
                    "show": True,
                    "position": "bottom",
                    "textBorderWidth": 2.5,
                    "formatter": "{b}",
                },
                "labelLayout": {"hideOverlap": True},
                "data": [
                    {
                        "name": pie.name,
                        "value": [round(pie.lon, 4), round(pie.lat, 4)],
                        "label": {"distance": round(pie.radius + 3, 1)},
                    }
                    for pie in pies.items
                ],
                "z": _Z_TOP,
                **_silent("place"),
            }
        )
    return series


def _strokes_series(strokes: Strokes) -> list[dict[str, Any]]:
    base: dict[str, Any] = {
        "type": "lines",
        "coordinateSystem": "geo",
        "polyline": True,
        "z": _Z_LAYER,
    }
    dash: dict[str, Any] = {"type": _DASH} if strokes.dashed else {}
    casing = {
        **base,
        "lineStyle": {"opacity": 1, "cap": "round", "join": "round"},
        "data": [
            {"coords": coords, "lineStyle": {"width": round(width + _STROKE_CASING, 2)}}
            for coords, width, _ in strokes.items
        ],
        **_silent(f"{strokes.role}Casing"),
    }
    stroke = {
        **base,
        "name": strokes.role,
        "mapRole": strokes.role,
        "legendHoverLink": False,
        "lineStyle": {"opacity": 1, "cap": "round", "join": "round", **dash},
        "emphasis": {"disabled": True},
        "data": [
            {"name": tip, "coords": coords, "lineStyle": {"width": width}}
            for coords, width, tip in strokes.items
        ],
        "tooltip": {"formatter": "{b}"},
    }
    return [casing, stroke]


def _ground_geo(
    ground: Ground,
    window: Window,
    frame: dict[str, Any],
    maps: dict[str, Any],
    *,
    with_context: bool,
) -> list[dict[str, Any]]:
    """The geo components the layers stand on: the window as land with a
    context, else the run's outline over its backdrop; the regions on top."""
    geo: list[dict[str, Any]] = []
    if ground.bare:
        maps["outline"] = _collection(ground.outline)
        geo.append(
            {
                "map": "outline",
                "silent": True,
                "itemStyle": {"areaColor": "rgba(0,0,0,0)", "borderWidth": 0},
                **frame,
            }
        )
    elif with_context:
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
                # the model regions part in the borders' colour
                "borderRole": "stateBorder",
                **frame,
            }
        )
    return geo


def _layer_series(
    layer: Layer, frame: dict[str, Any], maps: dict[str, Any]
) -> dict[str, Any]:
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
    return entry


Overlay = Cells | Choropleth | Raster | Points | Strokes | Pies | SizeKey


def _overlay_series(
    overlays: tuple[Overlay, ...],
    window: Window,
    frame: dict[str, Any],
    maps: dict[str, Any],
) -> tuple[
    list[dict[str, Any]], list[dict[str, Any]], list[str | dict[str, Any]], int | None
]:
    """The overlays' series in drawing order, those drawn over the context
    (pies), their legend entries, and where among the first the banded one
    (cells or choropleth) sits."""
    series: list[dict[str, Any]] = []
    over: list[dict[str, Any]] = []
    legend_names: list[str | dict[str, Any]] = []
    banded_index: int | None = None
    for overlay in overlays:
        if isinstance(overlay, Cells):
            banded_index = len(series)
            series.append(_cells_series(overlay, window))
        elif isinstance(overlay, Choropleth):
            banded_index = len(series)
            series.append(_choropleth_series(overlay, window, frame, maps))
        elif isinstance(overlay, Raster):
            series.append(_raster_series(overlay))
            series.extend(_key_series(name, role) for name, role, _ in overlay.legend)
            legend_names.extend(
                _key_entry(name, icon) for name, _, icon in overlay.legend
            )
        elif isinstance(overlay, Points):
            if overlay.color_key is not None:
                legend_names.append(overlay.name)
            series.append(_points_series(overlay))
        elif isinstance(overlay, Pies):
            legend_names.extend(overlay.legend)
            over.extend(_pies_series(overlay))
        elif isinstance(overlay, SizeKey):
            continue  # a graphic, not a series
        else:
            series.extend(_strokes_series(overlay))
    return series, over, legend_names, banded_index


def _shaded_visual_map(
    layers: list[Layer], unit: str | None, offset: int
) -> dict[str, Any]:
    """The continuous colour bar of a shaded layer; the layers' series start
    at `offset`."""
    values = [v for layer in layers for v in layer.values if v is not None]
    low = min(values, default=0.0)
    lowest = min(low, 0.0) if low > 0 else low
    highest = max(values, default=1.0)
    return {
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
        "seriesIndex": [offset + i for i in range(len(layers))],
        "colorKey": {"dimension": "value", "value": "sequential"},
        **({"unit": unit} if unit else {}),
    }


def polygons(
    layers: list[Layer],
    ground: Ground,
    window: Window,
    *,
    unit: str | None,
    shaded: bool,
    context: MapContext | None = None,
    overlays: tuple[Overlay, ...] = (),
) -> tuple[Drawn, dict[str, Any]]:
    """The layers and overlays on `ground` inside `window`, and the maps to carry.

    `shaded` draws the single layer under a sequential `visualMap` of its
    values; otherwise each layer is a legend entry coloured by its `color_key`.
    With `context` the whole window is land and the ground's outline and
    backdrop give way to the context's own coast, borders and areas; its
    regions stay. Overlays draw in their order over the layers; a `Cells` or
    `Choropleth` overlay brings its own piecewise visualMap, so a map carries
    a visualMap or a legend, never both. A choropleth is the model regions,
    so the ground's region borders give way to it.
    """
    maps: dict[str, Any] = {}
    banded = [o for o in overlays if isinstance(o, Cells | Choropleth)]
    if len(banded) > 1:
        msg = "a map draws one banded overlay: a cell raster or a choropleth"
        raise ValueError(msg)
    choropleth = next((o for o in banded if isinstance(o, Choropleth)), None)
    bottom = _BAR_ROOM if shaded else _BANDS_ROOM if banded else _PAD
    frame = _frame(window, bottom)
    if choropleth is not None:
        ground = replace(ground, regions=None)
    geo = _ground_geo(ground, window, frame, maps, with_context=context is not None)
    under: list[dict[str, Any]] = []
    over: list[dict[str, Any]] = []
    if context is not None:
        if choropleth is not None:
            places = [p for p in context.places if p.tier <= choropleth.place_tier]
            context = replace(context, places=places)
            under, over = _context_series(
                context, frame, maps, _OVER_LAYERS - _UNDER_CHOROPLETH
            )
        else:
            under, over = _context_series(context, frame, maps)
    series = [_layer_series(layer, frame, maps) for layer in layers]
    legend_names: list[str | dict[str, Any]] = [layer.name for layer in layers]
    drawn, on_top, keys, banded_at = _overlay_series(overlays, window, frame, maps)
    legend_names.extend(keys)
    banded_index = None if banded_at is None else len(under) + len(series) + banded_at
    series.extend(drawn)
    over.extend(on_top)
    option: dict[str, Any] = {
        "tooltip": {
            "trigger": "item",
            # `{q}` is the amount in the chart's unit, its prefix moved by
            # the client so it reads under four digits (12.3 GW, not 12,345 MW)
            "formatter": "{b} · {a}: {q}",
            # a map fills its column: the hover card stays inside it
            "confine": True,
        },
        "geo": geo,
        "series": [*under, *series, *over],
        # the client sizes the card from its own width, so the window keeps its
        # shape on every screen: plot height = plot width x aspect, plus the frame
        "windowAspect": window.aspect,
        "frame": {"top": _PAD, "bottom": bottom, "left": _PAD, "right": _PAD},
    }
    graphic = [_size_key(o, bottom) for o in overlays if isinstance(o, SizeKey)]
    if context is not None and context.credits:
        graphic.append(_credit(context.credits, bottom))
    if graphic:
        option["graphic"] = graphic
    if shaded:
        option["visualMap"] = _shaded_visual_map(layers, unit, len(under))
    elif banded_index is not None:
        option["visualMap"] = _bands_visual_map(
            banded[0].bands,
            banded_index,
            dimension=2 if isinstance(banded[0], Cells) else None,
        )
    elif legend_names:
        option["legend"] = {**LEGEND, "data": legend_names}
        # a legend of stand-ins has nothing to toggle
        if any(isinstance(o, Raster) and o.legend for o in overlays):
            option["legend"]["selectedMode"] = False
    return Drawn(option, window.height(bottom - _PAD)), maps
