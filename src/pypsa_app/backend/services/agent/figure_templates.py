"""Figure templates: the one layout of every standard chart the assistant draws.

The results analyst hands over numbers (`draw_figure(kind, data)`), the
assumptions service hands over its cost tables, the Figures gallery hands
over fixture data, and all three get the same `figure.json` back, so what
the gallery shows is what a session draws. Series names and category values
are carrier or technology ids, never display names: the client colours them
from its carrier registry and renders the display names at draw time.

Every template returns a full figure (`version`, `option`, `datasets`,
`height`, `maps`) already passed through `validate_figure`. A payload that
cannot be drawn raises `FigureTemplateError`, whose detail names the problem
(the cycle in a sankey, a mismatched series length) for the model to fix.
"""

from __future__ import annotations

import importlib.resources
import json
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

import networkx as nx
from pydantic import BaseModel, Field, ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.agent.figure_spec import (
    MAX_HEIGHT,
    MIN_HEIGHT,
    validate_figure,
)

if TYPE_CHECKING:
    import pandas as pd

FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024

Kind = Literal[
    "grouped_bars",
    "stacked_bars",
    "energy_balance",
    "sankey",
    "capacity_map",
    "conversion_graph",
]
KINDS: tuple[str, ...] = (
    "grouped_bars",
    "stacked_bars",
    "energy_balance",
    "sankey",
    "capacity_map",
    "conversion_graph",
)

# Scenario (and planning-horizon) series in scenario order: Okabe-Ito,
# colour-blind safe, the same order in every chart of a session.
SCENARIO_PALETTE: tuple[str, ...] = (
    "#0072b2",
    "#e69f00",
    "#009e73",
    "#cc79a7",
    "#56b4e9",
    "#d55e00",
    "#f0e442",
    "#8c8c8c",
)

# ── house style ───────────────────────────────────────────────────────────

_LEGEND: dict[str, Any] = {
    "top": 0,
    "left": 0,
    "type": "scroll",
    "icon": "roundRect",
    "itemWidth": 12,
    "itemHeight": 12,
    "itemGap": 14,
}
_GRID: dict[str, Any] = {
    "left": 8,
    "right": 24,
    "top": 40,
    "bottom": 8,
    "containLabel": True,
}
_GRID_NO_LEGEND: dict[str, Any] = {**_GRID, "top": 24}
# `containLabel` reserves room for tick labels, not for a value axis' name
# running along it, so a chart with a vertical value axis gets this margin.
_AXIS_NAME_MARGIN = 44
_AXIS_LABEL: dict[str, Any] = {"hideOverlap": True}
_BAR_TOOLTIP: dict[str, Any] = {"trigger": "axis", "axisPointer": {"type": "shadow"}}
_BAR_MAX_WIDTH = 40
_PANEL_TITLE_STYLE: dict[str, Any] = {"fontSize": 12, "fontWeight": "normal"}

# Past this many categories, or with a label this long, bars go horizontal.
_HORIZONTAL_ABOVE = 6
_LONG_LABEL = 18
_MAX_SNAPSHOTS = 4000
_BASEMAP_RESOURCE = "basemaps/europe_countries.json"
_COORD_DECIMALS = 3


class FigureTemplateError(DomainError):
    """The data could not be drawn. Client- and model-facing."""

    status_code = 422


# ── payloads ──────────────────────────────────────────────────────────────


class NamedSeries(BaseModel):
    """One series: its id (a scenario or a carrier) and a value per category."""

    name: str = Field(min_length=1)
    data: list[float | None]


class GroupedBarsData(BaseModel):
    """Categories (carrier ids) with one series per scenario, in scenario order."""

    categories: list[str] = Field(min_length=1)
    series: list[NamedSeries] = Field(min_length=1)
    unit: str = Field(min_length=1)


class StackedBarsData(BaseModel):
    """Regions with one stacked series per carrier."""

    categories: list[str] = Field(min_length=1)
    series: list[NamedSeries] = Field(min_length=1)
    unit: str = Field(min_length=1)


class EnergyBalanceData(BaseModel):
    """Supply and withdrawal per carrier over snapshots, both given positive."""

    snapshots: list[str] = Field(min_length=2)
    supply: dict[str, list[float | None]] = Field(min_length=1)
    withdrawal: dict[str, list[float | None]] = Field(default_factory=dict)
    unit: str = "GW"


class SankeyLink(BaseModel):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    value: float = Field(ge=0)


class SankeyData(BaseModel):
    """Flows between named nodes; nodes may be listed to fix their order."""

    links: list[SankeyLink] = Field(min_length=1)
    nodes: list[str] | None = None
    unit: str = "TWh"


class MapBus(BaseModel):
    """One bus: where it is and what is built there, by carrier."""

    name: str = Field(min_length=1)
    lon: float | None = None
    lat: float | None = None
    capacity: dict[str, float] = Field(default_factory=dict)


class CapacityMapData(BaseModel):
    """Buses on a map, optionally over the study's regions with a metric each."""

    buses: list[MapBus] = Field(min_length=1)
    unit: str = "GW"
    regions: dict[str, Any] | None = None
    region_values: dict[str, float] | None = None
    region_label: str | None = None
    region_unit: str | None = None


# ── helpers ───────────────────────────────────────────────────────────────


def _height(px: float) -> int:
    return int(min(MAX_HEIGHT, max(MIN_HEIGHT, round(px))))


def _finish(
    option: dict[str, Any],
    datasets: dict[str, Any],
    *,
    height: int,
    maps: dict[str, Any] | None = None,
) -> dict[str, Any]:
    figure: dict[str, Any] = {
        "version": 1,
        "option": option,
        "datasets": datasets,
        "height": height,
    }
    if maps:
        figure["maps"] = maps
    validate_figure(json.dumps(figure).encode(), max_bytes=FIGURE_JSON_MAX_BYTES)
    return figure


def _dataset(columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    return {"columns": columns, "rows": rows}


def _check_lengths(series: list[NamedSeries], count: int, what: str) -> None:
    for entry in series:
        if len(entry.data) != count:
            msg = (
                f"series {entry.name!r} has {len(entry.data)} values for {count} {what}"
            )
            raise FigureTemplateError(msg)


def _goes_horizontal(categories: list[str]) -> bool:
    return len(categories) > _HORIZONTAL_ABOVE or any(
        len(c) > _LONG_LABEL for c in categories
    )


def _bar_axes(
    categories: list[str], unit: str, *, horizontal: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The category and value axes of a bar chart, in the given orientation.

    Horizontal bars list the first category at the top (`inverse`) and put
    the unit at the end of the value axis; vertical bars wrap long category
    labels onto a second line (never rotate them) and run the unit along
    the value axis.
    """
    category_axis: dict[str, Any] = {
        "type": "category",
        "data": categories,
        "axisTick": {"alignWithLabel": True},
    }
    value_axis: dict[str, Any] = {
        "type": "value",
        "name": unit,
        "axisLine": {"onZero": True},
        "splitLine": {"lineStyle": {"opacity": 0.4}},
    }
    if horizontal:
        category_axis["inverse"] = True
        category_axis["axisLabel"] = {**_AXIS_LABEL}
        value_axis["nameLocation"] = "middle"
        value_axis["nameGap"] = 26
        return value_axis, category_axis
    slot = max(56, min(150, 640 // max(1, len(categories)) - 10))
    category_axis["axisLabel"] = {
        "interval": 0,
        "width": slot,
        "overflow": "break",
        "lineHeight": 14,
    }
    value_axis["nameLocation"] = "middle"
    value_axis["nameGap"] = 38
    return category_axis, value_axis


def _bar_height(n_categories: int, bars_per_category: int, *, horizontal: bool) -> int:
    if not horizontal:
        return 360
    return _height(80 + n_categories * (10 + 9 * bars_per_category))


# ── grouped bars ──────────────────────────────────────────────────────────


def grouped_bars(data: GroupedBarsData) -> dict[str, Any]:
    """Bars per category, one series per scenario in scenario order.

    Many or long categories flip the chart horizontal, sorted by the first
    series so the biggest sits on top. A single series colours each bar by
    its category (the client resolves carrier colours per item); several
    take the scenario palette in order.
    """
    _check_lengths(data.series, len(data.categories), "categories")
    horizontal = _goes_horizontal(data.categories)
    order = list(range(len(data.categories)))
    if horizontal:
        first = data.series[0].data
        order.sort(key=lambda i: -(first[i] or 0.0))
    categories = [data.categories[i] for i in order]
    single = len(data.series) == 1
    series: list[dict[str, Any]] = []
    for index, entry in enumerate(data.series):
        values = [entry.data[i] for i in order]
        item: dict[str, Any] = {
            "type": "bar",
            "name": entry.name,
            "barMaxWidth": _BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
        }
        if single:
            item["colorBy"] = "data"
            item["data"] = [
                {"name": c, "value": v} for c, v in zip(categories, values, strict=True)
            ]
        else:
            item["data"] = values
            item["itemStyle"] = {
                "color": SCENARIO_PALETTE[index % len(SCENARIO_PALETTE)]
            }
        series.append(item)
    x_axis, y_axis = _bar_axes(categories, data.unit, horizontal=horizontal)
    grid = _GRID_NO_LEGEND if single else _GRID
    option: dict[str, Any] = {
        "grid": {**grid, "bottom": _AXIS_NAME_MARGIN}
        if horizontal
        else {**grid, "left": _AXIS_NAME_MARGIN},
        "xAxis": x_axis,
        "yAxis": y_axis,
        "tooltip": _BAR_TOOLTIP,
        "series": series,
    }
    if not single:
        option["legend"] = {**_LEGEND, "data": [s.name for s in data.series]}
    return _finish(
        option,
        {},
        height=_bar_height(len(categories), len(data.series), horizontal=horizontal),
    )


# ── stacked bars ──────────────────────────────────────────────────────────


def stacked_bars(data: StackedBarsData) -> dict[str, Any]:
    """One stack per category (a region), one series per carrier, biggest first."""
    _check_lengths(data.series, len(data.categories), "categories")
    totals = [
        sum(s.data[i] or 0.0 for s in data.series) for i in range(len(data.categories))
    ]
    order = sorted(range(len(data.categories)), key=lambda i: -totals[i])
    categories = [data.categories[i] for i in order]
    horizontal = _goes_horizontal(categories)
    series = [
        {
            "type": "bar",
            "name": entry.name,
            "stack": "total",
            "barMaxWidth": _BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
            "data": [entry.data[i] for i in order],
        }
        for entry in data.series
    ]
    x_axis, y_axis = _bar_axes(categories, data.unit, horizontal=horizontal)
    option: dict[str, Any] = {
        "grid": {**_GRID, "bottom": _AXIS_NAME_MARGIN}
        if horizontal
        else {**_GRID, "left": _AXIS_NAME_MARGIN},
        "legend": {**_LEGEND, "data": [s.name for s in data.series]},
        "xAxis": x_axis,
        "yAxis": y_axis,
        "tooltip": _BAR_TOOLTIP,
        "series": series,
    }
    return _finish(
        option, {}, height=_bar_height(len(categories), 1, horizontal=horizontal)
    )


# ── energy balance over time ──────────────────────────────────────────────


def energy_balance(data: EnergyBalanceData) -> dict[str, Any]:
    """Supply stacked above a shared time axis, withdrawal stacked below it.

    Two grids: the top holds the supply stack, the bottom the withdrawal
    stack on an inverted axis so it hangs from the shared axis, whose labels
    sit in the gap between them. One crosshair spans both, one slider zooms
    both. The bottom grid is dropped when there is no withdrawal.
    """
    count = len(data.snapshots)
    if count > _MAX_SNAPSHOTS:
        msg = (
            f"{count} snapshots is over the {_MAX_SNAPSHOTS} the chart can carry; "
            "aggregate to three-hourly or a representative period first"
        )
        raise FigureTemplateError(msg)
    for name, values in (*data.supply.items(), *data.withdrawal.items()):
        if len(values) != count:
            msg = f"{name!r} has {len(values)} values for {count} snapshots"
            raise FigureTemplateError(msg)
    supply = list(data.supply)
    withdrawal = list(data.withdrawal)
    columns = ["snapshot", *supply, *withdrawal]
    rows = [
        [
            data.snapshots[i],
            *(data.supply[c][i] for c in supply),
            *(data.withdrawal[c][i] for c in withdrawal),
        ]
        for i in range(count)
    ]

    def area(name: str, stack: str, grid: int) -> dict[str, Any]:
        return {
            "type": "line",
            "name": name,
            "stack": stack,
            "xAxisIndex": grid,
            "yAxisIndex": grid,
            "areaStyle": {"opacity": 0.85},
            "lineStyle": {"width": 0.5},
            "showSymbol": False,
            "emphasis": {"focus": "series"},
            "datasetId": "balance",
            "encode": {"x": "snapshot", "y": name},
        }

    two = bool(withdrawal)
    series = [area(c, "supply", 0) for c in supply] + [
        area(c, "withdrawal", 1) for c in withdrawal
    ]
    time_axis: dict[str, Any] = {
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
    value_axis: dict[str, Any] = {
        "type": "value",
        "name": data.unit,
        "nameLocation": "middle",
        "nameGap": 40,
        "splitLine": {"lineStyle": {"opacity": 0.4}},
    }
    slider_bottom = 12
    slider_height = 22
    option: dict[str, Any] = {
        "dataset": [{"id": "balance"}],
        "legend": {**_LEGEND, "data": [*supply, *withdrawal]},
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "cross", "animation": False},
        },
        "axisPointer": {"link": [{"xAxisIndex": "all"}]},
        "dataZoom": [
            {
                "type": "slider",
                "xAxisIndex": [0, 1] if two else [0],
                "bottom": slider_bottom,
                "height": slider_height,
                "brushSelect": False,
            },
            {"type": "inside", "xAxisIndex": [0, 1] if two else [0]},
        ],
        "series": series,
    }
    grid_bottom = slider_bottom + slider_height + 30
    if two:
        option["grid"] = [
            {
                "left": _AXIS_NAME_MARGIN,
                "right": 24,
                "top": 36,
                "bottom": "54%",
                "containLabel": True,
            },
            {
                "left": _AXIS_NAME_MARGIN,
                "right": 24,
                "top": "54%",
                "bottom": grid_bottom,
                "containLabel": True,
            },
        ]
        option["xAxis"] = [
            {
                **time_axis,
                "gridIndex": 0,
                "axisLabel": {"show": False},
                "axisTick": {"show": False},
            },
            {**time_axis, "gridIndex": 1, "position": "top"},
        ]
        option["yAxis"] = [
            {**value_axis, "gridIndex": 0, "name": f"Supply ({data.unit})"},
            {
                **value_axis,
                "gridIndex": 1,
                "inverse": True,
                "name": f"Withdrawal ({data.unit})",
            },
        ]
        height = 460
    else:
        option["grid"] = {**_GRID, "left": _AXIS_NAME_MARGIN, "bottom": grid_bottom}
        option["xAxis"] = time_axis
        option["yAxis"] = value_axis
        height = 360
    return _finish(option, {"balance": _dataset(columns, rows)}, height=height)


# ── sankey ────────────────────────────────────────────────────────────────


def _find_cycle(nodes: list[str], edges: dict[str, list[str]]) -> list[str] | None:
    """One cycle of the link graph as a node path, or None when it is a DAG."""
    white, grey, black = 0, 1, 2
    state = dict.fromkeys(nodes, white)
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = grey
        stack.append(node)
        for nxt in edges.get(node, []):
            if state[nxt] == grey:
                return [*stack[stack.index(nxt) :], nxt]
            if state[nxt] == white:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = black
        return None

    for node in nodes:
        if state[node] == white:
            found = visit(node)
            if found:
                return found
    return None


def sankey(data: SankeyData) -> dict[str, Any]:
    """Flows left to right; supply-side nodes left, demand-side right.

    A sankey is a DAG: a store drawn as one node with a link each way is a
    cycle, refused here with the cycle named, before ECharts throws on it.
    """
    nodes = list(data.nodes or [])
    for link in data.links:
        for name in (link.source, link.target):
            if name not in nodes:
                nodes.append(name)
    edges: dict[str, list[str]] = {}
    for link in data.links:
        if link.source == link.target:
            msg = f"link {link.source!r} -> {link.target!r} points at itself"
            raise FigureTemplateError(msg)
        edges.setdefault(link.source, []).append(link.target)
    cycle = _find_cycle(nodes, edges)
    if cycle:
        msg = (
            "the flows form a cycle (" + " -> ".join(cycle) + "); a sankey is a "
            "directed acyclic graph, so split a store into a charging sink and a "
            "discharging source"
        )
        raise FigureTemplateError(msg)
    sinks = [n for n in nodes if n not in edges]
    right_margin = min(180, max(60, 12 + 7 * max((len(n) for n in sinks), default=0)))
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}: {c} " + data.unit},
        "series": [
            {
                "type": "sankey",
                "name": "flows",
                "left": 8,
                "right": right_margin,
                "top": 12,
                "bottom": 12,
                "nodeAlign": "justify",
                "nodeWidth": 14,
                "nodeGap": 10,
                "draggable": False,
                "data": [{"name": n} for n in nodes],
                "links": [
                    {"source": link.source, "target": link.target, "value": link.value}
                    for link in data.links
                ],
                "emphasis": {"focus": "adjacency"},
                "lineStyle": {"color": "gradient", "curveness": 0.5, "opacity": 0.5},
                "label": {
                    "fontSize": 11,
                    "overflow": "truncate",
                    "width": right_margin,
                },
            }
        ],
    }
    return _finish(option, {}, height=_height(300 + 12 * max(0, len(nodes) - 10)))


# ── capacity map ──────────────────────────────────────────────────────────


def basemap() -> dict[str, Any]:
    """The bundled Europe country outlines (Natural Earth 110m, clipped)."""
    package = "pypsa_app.backend.services.agent"
    text = importlib.resources.files(package).joinpath(_BASEMAP_RESOURCE).read_text()
    return cast("dict[str, Any]", json.loads(text))


def _round_coords(coords: Any) -> Any:
    if isinstance(coords, (int, float)):
        return round(coords, _COORD_DECIMALS)
    return [_round_coords(c) for c in coords]


def _bounds(coords: Any, box: list[float]) -> None:
    """Grow `box` (min lon, min lat, max lon, max lat) over a coordinates array."""
    if not isinstance(coords, list) or not coords:
        return
    if isinstance(coords[0], (int, float)):
        lon, lat = float(coords[0]), float(coords[1])
        box[0], box[1] = min(box[0], lon), min(box[1], lat)
        box[2], box[3] = max(box[2], lon), max(box[3], lat)
        return
    for c in coords:
        _bounds(c, box)


def capacity_map(data: CapacityMapData) -> dict[str, Any]:
    """A pie of capacity by carrier at every bus, over regions on a map.

    The map is the bundled Europe outline with the study's regions drawn on
    top (a region named like a country replaces it); a per-region metric
    turns the regions into a choropleth. Pies are anchored in geo coordinates
    and sized by the square root of the bus total. Buses without coordinates
    are skipped, and when none has any the fleet falls back to stacked bars.
    """
    located = [b for b in data.buses if b.lon is not None and b.lat is not None]
    carriers: list[str] = []
    for bus in data.buses:
        for carrier in bus.capacity:
            if carrier not in carriers:
                carriers.append(carrier)
    if not located:
        return stacked_bars(
            StackedBarsData(
                categories=[b.name for b in data.buses],
                series=[
                    NamedSeries(
                        name=c, data=[b.capacity.get(c, 0.0) for b in data.buses]
                    )
                    for c in carriers
                ],
                unit=data.unit,
            )
        )

    regions: list[dict[str, Any]] = []
    for feature in (data.regions or {}).get("features") or []:
        props = feature.get("properties") if isinstance(feature, dict) else None
        name = props.get("name") if isinstance(props, dict) else None
        geometry = feature.get("geometry") if isinstance(feature, dict) else None
        if not isinstance(name, str) or not isinstance(geometry, dict):
            msg = "every region feature needs a geometry and a properties.name"
            raise FigureTemplateError(msg)
        regions.append(
            {
                "type": "Feature",
                "properties": {"name": name},
                "geometry": {
                    "type": geometry.get("type"),
                    "coordinates": _round_coords(geometry.get("coordinates")),
                },
            }
        )
    region_names = {f["properties"]["name"] for f in regions}
    # The outline under the regions; a region named like a country (a
    # one-node-per-country study) replaces the country's own polygon.
    features = [
        {
            "type": "Feature",
            "properties": {"name": f["properties"]["name"]},
            "geometry": f["geometry"],
        }
        for f in basemap()["features"]
        if f["properties"]["name"] not in region_names
    ] + regions
    study = {"type": "FeatureCollection", "features": features}

    # Frame the buses (and the regions, when given) with a margin, not the
    # whole outline: a national study fills the card with its country.
    box = [math.inf, math.inf, -math.inf, -math.inf]
    for bus in located:
        _bounds([bus.lon, bus.lat], box)
    for feature in regions:
        _bounds(feature["geometry"].get("coordinates"), box)
    pad_lon = max(1.5, (box[2] - box[0]) * 0.15)
    pad_lat = max(1.0, (box[3] - box[1]) * 0.15)
    bounding = [
        [round(box[0] - pad_lon, 2), round(box[3] + pad_lat, 2)],
        [round(box[2] + pad_lon, 2), round(box[1] - pad_lat, 2)],
    ]

    totals = {b.name: sum(b.capacity.values()) for b in located}
    largest = max(totals.values()) or 1.0
    series: list[dict[str, Any]] = []
    choropleth = bool(data.region_values) and bool(region_names)
    if choropleth:
        assert data.region_values is not None  # noqa: S101 narrowed by `choropleth`
        series.append(
            {
                "type": "map",
                "name": data.region_label or "region",
                "map": "study",
                "geoIndex": 0,
                "data": [
                    {"name": name, "value": value}
                    for name, value in data.region_values.items()
                    if name in region_names
                ],
            }
        )
    for bus in located:
        total = totals[bus.name]
        radius = 6 + 22 * math.sqrt(total / largest) if total > 0 else 0
        if radius <= 0:
            continue
        series.append(
            {
                "type": "pie",
                "name": bus.name,
                "coordinateSystem": "geo",
                "center": [bus.lon, bus.lat],
                "radius": round(radius, 1),
                "label": {"show": False},
                "labelLine": {"show": False},
                "emphasis": {"scale": False},
                "itemStyle": {
                    "borderColor": "rgba(255,255,255,0.7)",
                    "borderWidth": 0.5,
                },
                "data": [
                    {"name": carrier, "value": value}
                    for carrier, value in bus.capacity.items()
                    if value > 0
                ],
            }
        )
    option: dict[str, Any] = {
        "legend": {**_LEGEND, "data": carriers},
        "tooltip": {"trigger": "item", "formatter": "{a}\n{b}: {c} " + data.unit},
        "geo": {
            "map": "study",
            "roam": False,
            "boundingCoords": bounding,
            "left": 8,
            "right": 8,
            "top": 36,
            "bottom": 8,
            "itemStyle": {
                "areaColor": "rgba(128,128,128,0.16)",
                "borderColor": "rgba(128,128,128,0.55)",
                "borderWidth": 0.6,
            },
            "emphasis": {"disabled": True},
            "select": {"disabled": True},
        },
        "series": series,
    }
    if choropleth:
        assert data.region_values is not None  # noqa: S101 narrowed by `choropleth`
        values = list(data.region_values.values())
        unit = f" {data.region_unit}" if data.region_unit else ""
        option["visualMap"] = {
            "type": "continuous",
            "seriesIndex": 0,
            "min": math.floor(min(values)),
            "max": math.ceil(max(values)),
            "text": [f"{data.region_label or 'value'}{unit}", ""],
            "textGap": 6,
            "orient": "horizontal",
            "right": 8,
            "bottom": 8,
            "itemWidth": 10,
            "itemHeight": 120,
            "calculable": False,
            "inRange": {"color": ["#e0f3f8", "#67a9cf", "#08306b"]},
        }
        option["tooltip"] = {"trigger": "item", "formatter": "{b}: {c}"}
    return _finish(option, {}, height=480, maps={"study": study})


# ── conversion graph ──────────────────────────────────────────────────────

# How a network converts energy between carriers, drawn as a graph: bus
# carriers are the hubs, a link carrier is a node between the carriers it
# draws from and the ones it feeds, a generator carrier a leaf into its bus,
# a storage carrier a leaf its bus cycles with (an edge each way). Nodes are
# filled by sector, edges carry the bus carrier they touch for the client to
# colour. Positions are computed here (Kamada-Kawai over the whole node
# graph, side ports such as an exhaust held at twice the length of a primary
# port), so the layout is deterministic and the chart renders without a
# force simulation; the client only pans and zooms.
_GRAPH_SYMBOL: dict[str, tuple[str, int]] = {
    "bus": ("circle", 26),
    "link": ("rect", 12),
    "generator": ("triangle", 11),
    "storage": ("diamond", 12),
}
_GRAPH_SIDE_PORT_LENGTH = 2.0
_GRAPH_COMPONENT_GAP = 0.35
_GRAPH_OTHER_SECTOR = "other"
_GRAPH_OTHER_COLOR = "#8c8c8c"
# The shape key in the legend: one entry per component kind, all in one
# grey so it reads as a key to the shapes, not another colour.
_GRAPH_KIND_LABELS: tuple[tuple[str, str], ...] = (
    ("bus", "Bus carrier"),
    ("link", "Link"),
    ("generator", "Generator"),
    ("storage", "Storage"),
)
_GRAPH_KIND_SWATCH = "#6b7280"
_GRAPH_WIDTH = 690
_GRAPH_TOP = 40
_GRAPH_BOTTOM = 30
_GRAPH_MAX_NODES = 400
# Past this share of the width a node's label sits on its left.
_GRAPH_LABEL_FLIP = 0.8


class GraphGenerator(BaseModel):
    """A generator carrier and the bus carrier it feeds."""

    name: str = Field(min_length=1)
    bus: str = Field(min_length=1)


class GraphStorage(BaseModel):
    """A store or storage-unit carrier and the bus carrier it cycles with."""

    name: str = Field(min_length=1)
    bus: str = Field(min_length=1)


class GraphLink(BaseModel):
    """A link carrier: the bus carriers it draws from and the ones it feeds."""

    name: str = Field(min_length=1)
    inputs: list[str] = Field(min_length=1)
    outputs: list[str] = Field(min_length=1)


class ConversionGraphData(BaseModel):
    """The carrier-level structure of a network: what converts into what.

    `buses` lists bus carriers (any carrier an edge names is added);
    `sectors` maps a carrier to its sector, the fill colour. A generator or
    storage without one takes its bus's sector, a link its first output's.
    """

    buses: list[str] = Field(default_factory=list)
    generators: list[GraphGenerator] = Field(default_factory=list)
    links: list[GraphLink] = Field(default_factory=list)
    storage: list[GraphStorage] = Field(default_factory=list)
    sectors: dict[str, str] = Field(default_factory=dict)


@dataclass
class _GraphNode:
    kind: str
    carrier: str
    # The bus whose sector the node inherits: its own for a bus, the bus it
    # attaches to for a generator or storage, the first output for a link.
    home: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.carrier)


def _graph_nodes(data: ConversionGraphData) -> list[_GraphNode]:
    buses = list(dict.fromkeys(data.buses))
    attached = [g.bus for g in data.generators] + [s.bus for s in data.storage]
    for bus in attached:
        if bus not in buses:
            buses.append(bus)
    for link in data.links:
        for bus in (*link.inputs, *link.outputs):
            if bus not in buses:
                buses.append(bus)
    nodes = [_GraphNode("bus", bus, bus) for bus in buses]
    nodes += [_GraphNode("link", link.name, link.outputs[0]) for link in data.links]
    nodes += [_GraphNode("generator", g.name, g.bus) for g in data.generators]
    nodes += [_GraphNode("storage", s.name, s.bus) for s in data.storage]
    seen: set[tuple[str, str]] = set()
    for node in nodes:
        if node.key in seen:
            msg = f"{node.kind} {node.carrier!r} is listed twice"
            raise FigureTemplateError(msg)
        seen.add(node.key)
    return nodes


def _graph_edges(
    data: ConversionGraphData,
) -> list[tuple[tuple[str, str], tuple[str, str], str, float]]:
    """(source, target, bus carrier, layout length) per edge, in draw order."""
    edges: list[tuple[tuple[str, str], tuple[str, str], str, float]] = [
        (("generator", g.name), ("bus", g.bus), g.bus, 1.0) for g in data.generators
    ]
    for s in data.storage:
        edges.append((("bus", s.bus), ("storage", s.name), s.bus, 1.0))
        edges.append((("storage", s.name), ("bus", s.bus), s.bus, 1.0))
    for link in data.links:
        node = ("link", link.name)
        for i, bus in enumerate(dict.fromkeys(link.inputs)):
            edges.append(
                (("bus", bus), node, bus, 1.0 if i == 0 else _GRAPH_SIDE_PORT_LENGTH)
            )
        for i, bus in enumerate(dict.fromkeys(link.outputs)):
            edges.append(
                (node, ("bus", bus), bus, 1.0 if i == 0 else _GRAPH_SIDE_PORT_LENGTH)
            )
    return edges


def _graph_positions(
    keys: list[tuple[str, str]],
    edges: list[tuple[tuple[str, str], tuple[str, str], str, float]],
    *,
    aspect: float,
) -> dict[tuple[str, str], tuple[float, float]]:
    """Kamada-Kawai per connected component, components side by side.

    Scaled to `_GRAPH_WIDTH` across and stretched to the card's aspect, so
    the view (which keeps the aspect ratio when it fits the extent) fills
    the card instead of a square in its middle.
    """
    graph = nx.Graph()
    graph.add_nodes_from(keys)
    for source, target, _, length in edges:
        # A node touching a bus twice (a storage loop) keeps the shorter length.
        previous = graph.get_edge_data(source, target, {}).get("length")
        graph.add_edge(source, target, length=min(length, previous or length))
    positions: dict[tuple[str, str], tuple[float, float]] = {}
    offset = 0.0
    components = sorted(
        nx.connected_components(graph), key=lambda c: (-len(c), sorted(c))
    )
    for component in components:
        if len(component) == 1:
            positions[next(iter(component))] = (offset, 0.0)
            offset += _GRAPH_COMPONENT_GAP
            continue
        # Deterministic: networkx seeds Kamada-Kawai from a circular layout.
        placed = nx.kamada_kawai_layout(graph.subgraph(component), weight="length")
        xs = [float(p[0]) for p in placed.values()]
        left = min(xs)
        for key, point in placed.items():
            positions[key] = (float(point[0]) - left + offset, float(point[1]))
        offset += (max(xs) - left) + _GRAPH_COMPONENT_GAP
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    width = (max(xs) - min(xs)) or 1.0
    height = (max(ys) - min(ys)) or 1.0
    # Stretch the taller axis so the extent has the card's aspect ratio.
    scale_x = _GRAPH_WIDTH / width
    scale_y = (_GRAPH_WIDTH / aspect) / height
    return {
        key: (round((x - min(xs)) * scale_x, 1), round((y - min(ys)) * scale_y, 1))
        for key, (x, y) in positions.items()
    }


def _graph_sectors(
    nodes: list[_GraphNode], sectors: dict[str, str]
) -> tuple[dict[tuple[str, str], str], list[str]]:
    """Each node's sector and the sector order (given order, then by name)."""
    bus_sector = {
        n.carrier: sectors.get(n.carrier, _GRAPH_OTHER_SECTOR)
        for n in nodes
        if n.kind == "bus"
    }
    of_node = {
        n.key: (
            bus_sector[n.carrier]
            if n.kind == "bus"
            else sectors.get(n.carrier, bus_sector.get(n.home, _GRAPH_OTHER_SECTOR))
        )
        for n in nodes
    }
    used = set(of_node.values())
    order = [s for s in dict.fromkeys(sectors.values()) if s in used]
    order += sorted(s for s in used if s not in order and s != _GRAPH_OTHER_SECTOR)
    if _GRAPH_OTHER_SECTOR in used:
        order.append(_GRAPH_OTHER_SECTOR)
    return of_node, order


def _graph_names(nodes: list[_GraphNode]) -> dict[tuple[str, str], str]:
    """Node names: the carrier, qualified by kind where two kinds share it.

    A pypsa-eur store often carries its bus's name (`battery` on the
    `battery` bus); the bus keeps the plain name, the others say what they
    are, so every graph node name stays unique.
    """
    kinds_of: dict[str, set[str]] = {}
    for node in nodes:
        kinds_of.setdefault(node.carrier, set()).add(node.kind)
    return {
        node.key: (
            node.carrier
            if node.kind == "bus" or kinds_of[node.carrier] == {node.kind}
            else f"{node.carrier} ({node.kind})"
        )
        for node in nodes
    }


def conversion_graph(data: ConversionGraphData) -> dict[str, Any]:
    """What converts into what: bus carriers as hubs, every component between.

    Refuses an empty graph and one past `_GRAPH_MAX_NODES` nodes. Node fill
    is the sector (legend), node shape the component kind, and every edge
    names the bus carrier it touches as `carrier` for the client to colour.
    """
    nodes = _graph_nodes(data)
    edges = _graph_edges(data)
    if not edges:
        msg = "nothing to draw: no generator, storage or link names a bus carrier"
        raise FigureTemplateError(msg)
    if len(nodes) > _GRAPH_MAX_NODES:
        msg = (
            f"{len(nodes)} nodes exceed the {_GRAPH_MAX_NODES} the graph can show; "
            "aggregate carriers or draw one sector"
        )
        raise FigureTemplateError(msg)
    height = _height(400 + 3.2 * len(nodes))
    positions = _graph_positions(
        [n.key for n in nodes],
        edges,
        aspect=_GRAPH_WIDTH / (height - _GRAPH_TOP - _GRAPH_BOTTOM),
    )
    of_node, order = _graph_sectors(nodes, data.sectors)
    palette = [c for c in SCENARIO_PALETTE if c != _GRAPH_OTHER_COLOR]
    colour = {
        sector: _GRAPH_OTHER_COLOR
        if sector == _GRAPH_OTHER_SECTOR
        else palette[i % len(palette)]
        for i, sector in enumerate(order)
    }
    names = _graph_names(nodes)
    items: list[dict[str, Any]] = []
    for node in nodes:
        symbol, size = _GRAPH_SYMBOL[node.kind]
        x, y = positions[node.key]
        item: dict[str, Any] = {
            "name": names[node.key],
            "carrier": node.carrier,
            "kind": node.kind,
            "category": order.index(of_node[node.key]),
            "x": x,
            "y": y,
            "symbol": symbol,
            "symbolSize": size,
            "itemStyle": {"color": colour[of_node[node.key]]},
        }
        label: dict[str, Any] = {}
        if node.kind == "bus":
            label = {"fontSize": 12, "fontWeight": "bold"}
        # A label runs off the card from a node near its right edge.
        if x > _GRAPH_LABEL_FLIP * _GRAPH_WIDTH:
            label["position"] = "left"
        if label:
            item["label"] = label
        items.append(item)
    # Two legends: the sectors (fills) at the top, the shape key along the
    # bottom, whose entries name the categories of a data-less second series
    # and carry their own icon (the legend's roundRect would otherwise win
    # over the category symbol). Bottom so a long sector row never pages
    # the shapes out of sight.
    kind_entries: list[dict[str, Any]] = [
        {"name": label, "icon": _GRAPH_SYMBOL[kind][0]}
        for kind, label in _GRAPH_KIND_LABELS
    ]
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}"},
        "legend": [
            {**_LEGEND, "data": order},
            {
                **_LEGEND,
                "top": None,
                "bottom": 0,
                "type": "plain",
                "selectedMode": False,
                "data": kind_entries,
            },
        ],
        "series": [
            {
                "type": "graph",
                "name": "conversions",
                "layout": "none",
                "roam": True,
                "scaleLimit": {"min": 0.6, "max": 4},
                "top": _GRAPH_TOP,
                "left": 8,
                "right": 8,
                "bottom": _GRAPH_BOTTOM,
                "categories": [
                    {"name": sector, "itemStyle": {"color": colour[sector]}}
                    for sector in order
                ],
                "data": items,
                "links": [
                    {"source": names[source], "target": names[target], "carrier": bus}
                    for source, target, bus, _ in edges
                ],
                # An explicit series colour: the client leaves a coloured
                # series alone, and it is the fill of anything uncategorised.
                "itemStyle": {
                    "color": _GRAPH_OTHER_COLOR,
                    "borderColor": "#ffffff",
                    "borderWidth": 1,
                },
                "label": {"show": True, "position": "right", "fontSize": 10},
                "labelLayout": {"hideOverlap": True},
                "lineStyle": {"curveness": 0.25, "opacity": 0.75, "width": 1.5},
                "edgeSymbol": ["none", "arrow"],
                "edgeSymbolSize": 6,
                "emphasis": {"focus": "adjacency", "lineStyle": {"width": 3}},
            },
            {
                "type": "graph",
                "name": "kinds",
                "layout": "none",
                "silent": True,
                "tooltip": {"show": False},
                "data": [],
                "links": [],
                "categories": [
                    {
                        "name": label,
                        "symbol": _GRAPH_SYMBOL[kind][0],
                        "itemStyle": {"color": _GRAPH_KIND_SWATCH},
                    }
                    for kind, label in _GRAPH_KIND_LABELS
                ],
                "itemStyle": {"color": _GRAPH_KIND_SWATCH},
            },
        ],
    }
    return _finish(option, {}, height=height)


# ── assumptions ───────────────────────────────────────────────────────────

# The quantities the assumptions chart draws: dataset column, panel title
# with its unit, the prepared table's value column and the `has_<attr>`
# column that says whether the raw data provided it (a fill value draws
# nothing). Investment is split by its unit so per-kW and per-kWh never
# share an axis; a capex in neither unit (DAC's per tCO2/h) is not charted.
_ASSUMPTION_PANELS: tuple[tuple[str, str, str, str, str], ...] = (
    ("capex_eur_per_kw", "Investment", "EUR/kW", "investment", "has_investment"),
    ("capex_eur_per_kwh", "Storage", "EUR/kWh", "investment", "has_investment"),
    ("efficiency", "Efficiency", "per unit", "efficiency", "has_efficiency"),
    ("fuel_eur_per_mwh_th", "Fuel cost", "EUR/MWh th", "fuel", "has_fuel"),
)
_CF_KEY = "efficiency"
_ROW_HEIGHT = 300
_ROW_HEIGHT_DENSE = 260
# Past this many rows, rows get the dense height.
_ROWS_BEFORE_DENSE = 2
# Technologies a row holds before the next panel starts a new row.
_MAX_ROW_SLOTS = 7
# The card width the templates lay out for; slot widths derive from it.
_CANVAS_WIDTH = 690
_WIDE_SLOT = 70
_TAG_SLOT = 110
_ROW_TITLE = 52
_PANEL_GAP = 6.0
_PANEL_MIN_SHARE = 0.28
_LABEL_STYLE: dict[str, Any] = {"fontSize": 10, "color": "#6b7280"}
_TAG_RICH: dict[str, Any] = {
    "t": {"fontSize": 9, "fontStyle": "italic", "color": "#6b7280", "lineHeight": 12}
}
_SECTOR_LINE: dict[str, Any] = {"type": "dashed", "color": "#9ca3af", "opacity": 0.7}
# Across horizons a technology keeps its carrier colour and each later
# horizon is toned down: the first at full strength, the last at this.
_LAST_HORIZON_OPACITY = 0.35
_HORIZON_SWATCH = "#6b7280"


def _horizon_opacity(index: int, count: int) -> float:
    if count <= 1:
        return 1.0
    return round(1 - (1 - _LAST_HORIZON_OPACITY) * index / (count - 1), 3)


def _horizon_legend(horizons: list[str]) -> dict[str, Any]:
    """Grey swatches fading like the bars, one per horizon."""
    return {
        **_LEGEND,
        "left": "center",
        "data": [
            {
                "name": horizon,
                "itemStyle": {
                    "color": _HORIZON_SWATCH,
                    "opacity": _horizon_opacity(index, len(horizons)),
                },
            }
            for index, horizon in enumerate(horizons)
        ],
    }


EfficiencyKind = Literal["efficiency", "cop", "round_trip"]
_KIND_TAG: dict[str, str] = {"cop": "COP", "round_trip": "round trip"}
_KIND_NOTE: dict[str, str] = {
    "cop": "COP for heat pumps",
    "round_trip": "round trip for storage",
}


class CapacityFactor(BaseModel):
    """A renewable's mean capacity factor across the model's regions."""

    low_region: str
    low: float
    high_region: str
    high: float
    mean: float


class Efficiency(BaseModel):
    """A conversion efficiency the cost table does not carry as such.

    A heat pump's coefficient of performance, a storage's round-trip
    efficiency, or a fuel process with its side products (output per unit
    of input, e.g. the electricity a biomass-to-liquid plant exports).
    """

    value: float
    kind: EfficiencyKind = "efficiency"
    side_products: dict[str, float] = Field(default_factory=dict)


def _cell(row: pd.Series, value_col: str, has_col: str) -> float | None:
    if not bool(row.get(has_col, True)):
        return None
    try:
        number = float(row.get(value_col))
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def _is_storage_unit(unit: Any) -> bool:
    return isinstance(unit, str) and "Wh" in unit


def _is_power_unit(unit: Any) -> bool:
    """Per kW: the unit says so, or the table carries none (pypsa-eur's
    default); a capex in another unit (DAC's per tCO2/h) is not charted."""
    if not isinstance(unit, str) or not unit:
        return True
    return "kW" in unit and "Wh" not in unit


def _panel_value(
    row: pd.Series | None, key: str, value_col: str, has_col: str
) -> float | None:
    value = None if row is None else _cell(row, value_col, has_col)
    if key.startswith("capex"):
        unit = None if row is None else row.get("investment_unit")
        wanted = _is_storage_unit(unit) if key.endswith("kwh") else _is_power_unit(unit)
        if not wanted or value is None:
            return None
        return round(value / 1e3, 1) if key.endswith("kwh") else round(value / 1e3)
    if key == "fuel_eur_per_mwh_th":
        return None if not value else round(value, 1)
    return None if value is None else round(value, 2)


# A storage's charging and discharging technologies in the cost table: its
# power capacity costs the mean of the two, its round trip is their
# efficiencies multiplied.
StorageLink = tuple[str, str]
_POWER_KEY = "capex_eur_per_kw"


def _link_capex(table: pd.DataFrame, link: StorageLink) -> float | None:
    """Mean investment of a storage's charger and discharger, EUR/kW."""
    parts = []
    for name in link:
        if name not in table.index:
            return None
        value = _cell(table.loc[name], "investment", "has_investment")
        if value is None:
            return None
        parts.append(value)
    return round(sum(parts) / len(parts) / 1e3)


def _link_round_trips(
    tables: dict[int, pd.DataFrame],
    technologies: list[str],
    storage_links: dict[str, StorageLink],
) -> dict[str, Efficiency]:
    """Round-trip efficiencies from the first horizon that has both ends."""
    out: dict[str, Efficiency] = {}
    for tech in technologies:
        link = storage_links.get(tech)
        if link is None:
            continue
        for table in tables.values():
            ends = [
                _cell(table.loc[name], "efficiency", "has_efficiency")
                if name in table.index
                else None
                for name in link
            ]
            if all(e is not None for e in ends):
                product = math.prod(e for e in ends if e is not None)
                out[tech] = Efficiency(value=round(product, 2), kind="round_trip")
                break
    return out


_FUEL_KEY = "fuel_eur_per_mwh_th"


def _book_fuel(
    tech: str, fuel_of: dict[str, str], fuels: list[str], used_by: dict[str, list[str]]
) -> str:
    """The fuel `tech` burns, listed once, with `tech` among its consumers."""
    fuel = fuel_of.get(tech, tech)
    if fuel not in fuels:
        fuels.append(fuel)
    if tech != fuel and tech not in used_by.setdefault(fuel, []):
        used_by[fuel].append(tech)
    return fuel


def _assumption_values(
    tables: dict[int, pd.DataFrame],
    technologies: list[str],
    storage_links: dict[str, StorageLink],
    fuel_of: dict[str, str],
) -> _Values:
    """The tables read for the panels.

    The fuel panel is keyed by the fuel, not the technology burning it: a
    technology's fuel cost is booked under `fuel_of[tech]` (itself when it
    is a fuel row) and the technology is listed as its consumer.
    """
    keys = [p[0] for p in _ASSUMPTION_PANELS]
    columns = ["technology", *keys, "source"]
    datasets: dict[str, Any] = {}
    values: dict[str, dict[str, dict[str, float]]] = {k: {} for k in keys}
    fuels: list[str] = []
    used_by: dict[str, list[str]] = {}
    sources: dict[str, dict[str, str]] = {}
    for horizon, table in tables.items():
        h = str(horizon)
        rows: list[list[Any]] = []
        for tech in technologies:
            row = table.loc[tech] if tech in table.index else None
            cells: list[Any] = []
            for key, _t, _u, value_col, has_col in _ASSUMPTION_PANELS:
                value = _panel_value(row, key, value_col, has_col)
                if key == _POWER_KEY and tech in storage_links:
                    value = _link_capex(table, storage_links[tech])
                cells.append(value)
                if value is None:
                    continue
                if key == _FUEL_KEY:
                    fuel = _book_fuel(tech, fuel_of, fuels, used_by)
                    values[key].setdefault(h, {}).setdefault(fuel, value)
                else:
                    values[key].setdefault(h, {})[tech] = value
            source = "" if row is None else str(row.get("source") or "")
            if source:
                sources.setdefault(h, {})[tech] = source
            rows.append([tech, *cells, source])
        for fuel in fuels:
            if fuel in table.index and fuel not in sources.get(h, {}):
                fuel_source = str(table.loc[fuel].get("source") or "")
                if fuel_source:
                    sources.setdefault(h, {})[fuel] = fuel_source
        datasets[f"h{horizon}"] = _dataset(columns, rows)
    if used_by:
        datasets["fuels"] = _dataset(
            ["fuel", "used_by"],
            [[fuel, ", ".join(used_by.get(fuel, []))] for fuel in fuels],
        )
    return _Values(datasets, values, fuels, used_by, sources)


@dataclass
class _Panel:
    key: str
    title: str
    unit: str
    techs: list[str]


@dataclass
class _Values:
    """The prepared tables read once: values per panel, horizon and
    technology, the fuels the technologies burn with their consumers, and
    each row's source."""

    datasets: dict[str, Any]
    by_panel: dict[str, dict[str, dict[str, float]]]
    fuels: list[str]
    used_by: dict[str, list[str]]
    sources: dict[str, dict[str, str]]


@dataclass
class _Context:
    """What every panel of one assumptions chart draws from."""

    horizons: list[str]
    by_panel: dict[str, dict[str, dict[str, float]]]
    capacity_factors: dict[str, CapacityFactor]
    efficiencies: dict[str, Efficiency]
    sectors: dict[str, str]
    fuels: list[str] = field(default_factory=list)
    used_by: dict[str, list[str]] = field(default_factory=dict)
    sources: dict[str, dict[str, str]] = field(default_factory=dict)
    # A hover line that replaces the source, per horizon and technology:
    # what the user changed a value from.
    details: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def single(self) -> bool:
        return len(self.horizons) == 1


@dataclass
class _Layout:
    grids: list[dict[str, Any]] = field(default_factory=list)
    x_axes: list[dict[str, Any]] = field(default_factory=list)
    y_axes: list[dict[str, Any]] = field(default_factory=list)
    titles: list[dict[str, Any]] = field(default_factory=list)
    series: list[dict[str, Any]] = field(default_factory=list)


def _assumption_panels(technologies: list[str], ctx: _Context) -> list[_Panel]:
    """The panels with something to show, each over its technologies."""
    panels: list[_Panel] = []
    for key, title, unit, _v, _h in _ASSUMPTION_PANELS:
        provided = {t for by_tech in ctx.by_panel[key].values() for t in by_tech}
        if key == _CF_KEY:
            provided |= set(ctx.capacity_factors) | set(ctx.efficiencies)
        order = ctx.fuels if key == _FUEL_KEY else technologies
        techs = [t for t in order if t in provided]
        if techs:
            panels.append(_Panel(key, title, unit, techs))
    return panels


def _pack_rows(panels: list[_Panel]) -> list[list[_Panel]]:
    """Panels into rows, in order, each joining the first row with room for
    its technologies; a panel wider than a row takes one alone."""
    rows: list[list[_Panel]] = []
    for panel in panels:
        count = len(panel.techs)
        for row in rows:
            if sum(len(p.techs) for p in row) + count <= _MAX_ROW_SLOTS:
                row.append(panel)
                break
        else:
            rows.append([panel])
    return rows


def _sector_blocks(techs: list[str], sectors: dict[str, str]) -> list[tuple[str, int]]:
    """Contiguous runs of one sector along the panel's technologies."""
    blocks: list[tuple[str, int]] = []
    for tech in techs:
        name = sectors.get(tech, "")
        if blocks and blocks[-1][0] == name:
            blocks[-1] = (name, blocks[-1][1] + 1)
        else:
            blocks.append((name, 1))
    return blocks


def _sector_marks(
    *, x_index: int, y_index: int, blocks: list[tuple[str, int]]
) -> dict[str, Any]:
    """A data-less series on the panel's hidden slot axis carrying the
    dashed line between sectors and each sector's name over its slots."""
    lines: list[dict[str, Any]] = []
    areas: list[list[dict[str, Any]]] = []
    at = 0
    for name, count in blocks:
        if at:
            lines.append({"xAxis": at})
        areas.append([{"name": name, "xAxis": at}, {"xAxis": at + count}])
        at += count
    return {
        "type": "scatter",
        "name": "sectors",
        "xAxisIndex": x_index,
        "yAxisIndex": y_index,
        "silent": True,
        "data": [],
        "markLine": {
            "silent": True,
            "symbol": "none",
            "animation": False,
            "lineStyle": _SECTOR_LINE,
            "label": {"show": False},
            "data": lines,
        },
        "markArea": {
            "silent": True,
            "animation": False,
            "itemStyle": {"color": "transparent"},
            "label": {
                "show": True,
                "position": "insideTop",
                "distance": 2,
                "fontSize": 10,
                "fontStyle": "italic",
                "color": "#9ca3af",
                "formatter": "{b}",
            },
            "data": areas,
        },
    }


def _bar_panel_series(
    *, x_index: int, y_index: int, panel: _Panel, ctx: _Context
) -> list[dict[str, Any]]:
    """Vertical bars coloured by carrier, each later horizon toned down."""
    per_horizon = ctx.by_panel[panel.key]
    count = len(ctx.horizons)
    return [
        {
            "type": "bar",
            "name": horizon,
            "xAxisIndex": x_index,
            "yAxisIndex": y_index,
            "colorBy": "data",
            "barMaxWidth": 36 if ctx.single else 18,
            "barGap": "15%",
            "barCategoryGap": "45%",
            "itemStyle": {
                "borderRadius": [5, 5, 0, 0],
                "opacity": _horizon_opacity(h_index, count),
            },
            "label": {**_LABEL_STYLE, "show": ctx.single, "position": "top"},
            "data": [
                _bar_item(tech, per_horizon.get(horizon, {}).get(tech), ctx, horizon)
                for tech in panel.techs
            ],
        }
        for h_index, horizon in enumerate(ctx.horizons)
    ]


def _bar_item(
    tech: str, value: float | None, ctx: _Context, horizon: str
) -> dict[str, Any]:
    """One bar; its source travels as the hover's detail line, unless the
    user changed the value, which the line then says instead."""
    item: dict[str, Any] = {"name": tech, "value": value}
    detail = ctx.details.get(horizon, {}).get(tech)
    if detail:
        item["detail"] = detail
        return item
    source = ctx.sources.get(horizon, {}).get(tech)
    if source is None:
        users = ctx.used_by.get(tech, [])
        source = next(
            (
                ctx.sources.get(horizon, {}).get(u)
                for u in users
                if u in ctx.sources.get(horizon, {})
            ),
            None,
        )
    if source:
        item["detail"] = source
    return item


def _point_label(*, show: bool, tag: str | None) -> dict[str, Any]:
    formatter = "{@[1]}" if tag is None else f"{{@[1]}}\n{{t|{tag}}}"
    return {
        **_LABEL_STYLE,
        "show": show,
        "position": "top",
        "formatter": formatter,
        "rich": _TAG_RICH,
    }


def _range_series(
    *, x_index: int, y_index: int, tech: str, cf: CapacityFactor, tag: bool
) -> list[dict[str, Any]]:
    """A capacity factor as a line from the lowest to the highest region
    with a dash at the mean; the "capacity factor" tag beside the dash only
    when the slot is wide enough for it."""
    low, high, mean = round(cf.low, 2), round(cf.high, 2), round(cf.mean, 2)
    ends = [
        (cf.low_region, low, "bottom"),
        (cf.high_region, high, "top"),
    ]
    return [
        {
            "type": "line",
            "name": tech,
            "xAxisIndex": x_index,
            "yAxisIndex": y_index,
            "symbol": "circle",
            "symbolSize": 9,
            "lineStyle": {"width": 3},
            "z": 3,
            "data": [
                {
                    "name": region,
                    "value": [tech, value],
                    "label": {
                        **_LABEL_STYLE,
                        "show": True,
                        "position": position,
                        "formatter": "{@[1]}",
                    },
                }
                for region, value, position in ends
            ],
        },
        {
            "type": "scatter",
            "name": tech,
            "xAxisIndex": x_index,
            "yAxisIndex": y_index,
            "symbol": "rect",
            "symbolSize": [18, 3],
            "z": 4,
            "data": [
                {
                    "name": "mean",
                    "value": [tech, mean],
                    "label": {
                        **_LABEL_STYLE,
                        "show": tag,
                        "position": "right",
                        "distance": 12,
                        "fontSize": 9,
                        "fontStyle": "italic",
                        "formatter": "capacity factor",
                    },
                }
            ],
        },
    ]


def _efficiency_series(
    *, x_index: int, y_index: int, tech: str, eff: Efficiency, labels: bool
) -> list[dict[str, Any]]:
    """A given efficiency as a point tagged with its kind, its side products
    as hollow points named after what they are."""
    series: list[dict[str, Any]] = [
        {
            "type": "scatter",
            "name": tech,
            "xAxisIndex": x_index,
            "yAxisIndex": y_index,
            "symbol": "circle",
            "symbolSize": 12,
            "z": 3,
            "label": _point_label(show=labels, tag=_KIND_TAG.get(eff.kind)),
            "data": [{"name": eff.kind, "value": [tech, round(eff.value, 2)]}],
        }
    ]
    if eff.side_products:
        series.append(
            {
                "type": "scatter",
                "name": tech,
                "xAxisIndex": x_index,
                "yAxisIndex": y_index,
                "symbol": "emptyCircle",
                "symbolSize": 10,
                "z": 3,
                "label": {**_point_label(show=labels, tag=None), "rich": _TAG_RICH},
                "data": [
                    {
                        "name": product,
                        "value": [tech, round(value, 2)],
                        # One line, so it clears the main point's label above.
                        "label": {"formatter": f"{{@[1]}} {{t|{product}}}"},
                    }
                    for product, value in eff.side_products.items()
                ],
            }
        )
    return series


def _performance_series(
    *, x_index: int, y_index: int, panel: _Panel, ctx: _Context, tag: bool
) -> list[dict[str, Any]]:
    """The efficiency panel: ranges for capacity factors, tagged points for
    given efficiencies, plain points per horizon from the cost table."""
    series: list[dict[str, Any]] = []
    plain: list[str] = []
    for tech in panel.techs:
        if (cf := ctx.capacity_factors.get(tech)) is not None:
            series.extend(
                _range_series(
                    x_index=x_index, y_index=y_index, tech=tech, cf=cf, tag=tag
                )
            )
        elif (eff := ctx.efficiencies.get(tech)) is not None:
            series.extend(
                _efficiency_series(
                    x_index=x_index,
                    y_index=y_index,
                    tech=tech,
                    eff=eff,
                    labels=ctx.single,
                )
            )
        else:
            plain.append(tech)
    per_horizon = ctx.by_panel[panel.key]
    for h_index, horizon in enumerate(ctx.horizons):
        by_tech = per_horizon.get(horizon, {})
        points = [
            {"name": tech, "value": [tech, by_tech[tech]]}
            for tech in plain
            if tech in by_tech
        ]
        if not points:
            continue
        series.append(
            {
                "type": "scatter",
                "name": horizon,
                "xAxisIndex": x_index,
                "yAxisIndex": y_index,
                "colorBy": "data",
                "symbol": "circle",
                "symbolSize": 12,
                "z": 3,
                "itemStyle": {"opacity": _horizon_opacity(h_index, len(ctx.horizons))},
                "label": _point_label(show=ctx.single, tag=None),
                "data": points,
            }
        )
    return series


def _efficiency_subtext(panel: _Panel, ctx: _Context) -> str:
    """What the efficiency panel's marks mean, only the parts it shows."""
    parts = ["per unit"]
    if any(t in ctx.capacity_factors for t in panel.techs):
        parts.append("renewables: capacity factor, lowest to highest region")
    kinds = {ctx.efficiencies[t].kind for t in panel.techs if t in ctx.efficiencies}
    parts.extend(note for kind, note in _KIND_NOTE.items() if kind in kinds)
    if any(
        ctx.efficiencies[t].side_products for t in panel.techs if t in ctx.efficiencies
    ):
        parts.append("hollow: side product per unit of input")
    return " · ".join(parts)


_CHAR_WIDTH = {11: 6.2, 10: 5.6, 9: 5.0}
_GRID_BOTTOM = 8
_ROW_GAP = 14
_LABEL_LINE_HEIGHT = 14
_BASE_LABEL_LINES = 2


def _label_metrics(panel: _Panel, slot_px: float) -> tuple[int, int]:
    """The category labels' font size and line count for a slot width.

    Display names are the client's, so the ids stand in for them (with two
    characters of slack): the font shrinks when the longest word would not
    fit the slot, and the line count says how much room the row needs.
    """
    label_width = max(44, int(slot_px) - 8)
    longest_word = max((len(w) for t in panel.techs for w in t.split()), default=1)
    font = next(
        (f for f in (11, 10) if (longest_word + 2) * _CHAR_WIDTH[f] <= label_width),
        9,
    )
    per_line = max(1, int(label_width / _CHAR_WIDTH[font]))
    lines = max((math.ceil((len(t) + 2) / per_line) for t in panel.techs), default=1)
    return font, min(lines, 4)


def _row_extra_height(row: list[_Panel], widths: list[float]) -> int:
    """Extra row height for category labels deeper than two lines."""
    deepest = 0
    for panel, width in zip(row, widths, strict=True):
        slot_px = width / 100 * _CANVAS_WIDTH / len(panel.techs)
        deepest = max(deepest, _label_metrics(panel, slot_px)[1])
    return max(0, deepest - _BASE_LABEL_LINES) * _LABEL_LINE_HEIGHT


def _add_panel(
    layout: _Layout,
    *,
    panel: _Panel,
    ctx: _Context,
    left: float,
    width: float,
    row_top: int,
    row_height: int,
) -> None:
    """One panel: its grid, axes and title into the layout, then its series."""
    width_px = width / 100 * _CANVAS_WIDTH
    slot_px = width_px / len(panel.techs)
    font, _lines = _label_metrics(panel, slot_px)
    blocks = _sector_blocks(panel.techs, ctx.sectors)
    grouped = len(blocks) > 1
    grid_index = len(layout.grids)
    x_index = len(layout.x_axes)
    y_index = len(layout.y_axes)
    is_cf = panel.key == _CF_KEY
    layout.grids.append(
        {
            "left": f"{left:.2f}%",
            "width": f"{width:.2f}%",
            "top": row_top + _ROW_TITLE,
            # containLabel keeps the category labels inside this box.
            "height": row_height - _ROW_TITLE - _GRID_BOTTOM,
            "containLabel": True,
        }
    )
    layout.x_axes.append(
        {
            "type": "category",
            "gridIndex": grid_index,
            # A category may name related ids; the client shows them under
            # the label in parentheses and in the hover header.
            "data": [
                {"value": t, "note": ctx.used_by[t]}
                if panel.key == _FUEL_KEY and ctx.used_by.get(t)
                else t
                for t in panel.techs
            ],
            "axisTick": {"show": False},
            "axisLine": {"lineStyle": {"color": "#d1d5db"}},
            "axisLabel": {
                "fontSize": font,
                "interval": 0,
                "overflow": "break",
                "width": max(44, int(slot_px) - 8),
                # Room under a range's low-end label on the efficiency panel.
                "margin": 24 if is_cf and ctx.capacity_factors else 10,
                "lineHeight": _LABEL_LINE_HEIGHT,
            },
        }
    )
    layout.y_axes.append(
        {
            "type": "value",
            "gridIndex": grid_index,
            "min": 0,
            "axisLabel": {**_AXIS_LABEL, "fontSize": 10},
            "axisLine": {"show": False},
            "axisTick": {"show": False},
            "splitLine": {"lineStyle": {"type": "dashed", "opacity": 0.5}},
            "splitNumber": 4,
            # Headroom for value labels, more when sector names sit on top.
            "boundaryGap": ["0%", "45%" if grouped else "18%"],
        }
    )
    subtext = _efficiency_subtext(panel, ctx) if is_cf else panel.unit
    layout.titles.append(
        {
            "text": panel.title,
            "subtext": subtext,
            "left": f"{left:.2f}%",
            "top": row_top,
            "itemGap": 2,
            "textStyle": {"fontSize": 13, "fontWeight": 600},
            "subtextStyle": {
                "fontSize": 10,
                "width": int(width_px) - 4,
                "overflow": "break",
                "lineHeight": 13,
            },
        }
    )
    if is_cf:
        layout.series.extend(
            _performance_series(
                x_index=x_index,
                y_index=y_index,
                panel=panel,
                ctx=ctx,
                tag=slot_px >= _TAG_SLOT,
            )
        )
    else:
        layout.series.extend(
            _bar_panel_series(x_index=x_index, y_index=y_index, panel=panel, ctx=ctx)
        )
    if grouped:
        # A hidden axis over the slots, so a mark can sit between two of them.
        layout.x_axes.append(
            {
                "type": "value",
                "gridIndex": grid_index,
                "min": 0,
                "max": len(panel.techs),
                "show": False,
                # A second x axis defaults to the top and, even hidden,
                # containLabel would reserve room for its labels there.
                "position": "bottom",
                "axisLabel": {"show": False},
            }
        )
        layout.series.append(
            _sector_marks(x_index=x_index + 1, y_index=y_index, blocks=blocks)
        )


def _extra_datasets(technologies: list[str], ctx: _Context) -> dict[str, Any]:
    datasets: dict[str, Any] = {}
    if ctx.capacity_factors:
        datasets["capacity_factors"] = _dataset(
            ["technology", "low_region", "low", "high_region", "high", "mean"],
            [
                [t, cf.low_region, cf.low, cf.high_region, cf.high, cf.mean]
                for t, cf in ctx.capacity_factors.items()
                if t in technologies
            ],
        )
    if ctx.efficiencies:
        rows: list[list[Any]] = []
        for tech, eff in ctx.efficiencies.items():
            if tech not in technologies:
                continue
            rows.append([tech, eff.value, eff.kind])
            rows.extend(
                [f"{tech}: {product}", value, "side product"]
                for product, value in eff.side_products.items()
            )
        datasets["efficiencies"] = _dataset(["technology", "value", "kind"], rows)
    return datasets


def assumptions(  # noqa: PLR0913 the chart's inputs, keyword-only
    tables: dict[int, pd.DataFrame],
    technologies: list[str],
    capacity_factors: dict[str, CapacityFactor] | None = None,
    *,
    efficiencies: dict[str, Efficiency] | None = None,
    sectors: dict[str, str] | None = None,
    storage_links: dict[str, StorageLink] | None = None,
    fuel_of: dict[str, str] | None = None,
    details: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Vertical bars per quantity, costs first, performance after.

    Each panel shows only the technologies the cost data provides that
    quantity for, coloured by carrier, each later horizon toned down, the
    unit in the panel title. Panels flow into
    rows of at most `_MAX_ROW_SLOTS` technologies so every label has room.
    The efficiency panel is points: a renewable with a capacity factor draws
    its range across the model's regions with the mean marked, a given
    `Efficiency` is tagged with its kind (COP, round trip) and shows its
    side products as hollow points, the cost table's own efficiencies are
    plain points. `storage_links` names a storage's charger and discharger:
    the mean of their investments is its per-kW cost and the product of
    their efficiencies its round trip. `fuel_of` names the fuel a
    technology burns: the fuel panel is keyed by fuel, each naming its
    consumers. `sectors` names each technology's sector; where a panel
    holds more than one, a dashed line separates them and each is named
    over its slots. `details` (per horizon, per technology) replaces a bar's
    hover source line, for a value the user changed. A panel with nothing
    provided is dropped.
    """
    links = storage_links or {}
    read = _assumption_values(tables, technologies, links, fuel_of or {})
    datasets = read.datasets
    # A fuel sits with the sector of the first technology burning it.
    all_sectors = dict(sectors or {})
    for fuel, users in read.used_by.items():
        all_sectors.setdefault(fuel, all_sectors.get(users[0], ""))
    ctx = _Context(
        horizons=[str(h) for h in tables],
        by_panel=read.by_panel,
        capacity_factors=capacity_factors or {},
        # A given efficiency wins over one derived from the storage's ends.
        efficiencies={
            **_link_round_trips(tables, technologies, links),
            **(efficiencies or {}),
        },
        sectors=all_sectors,
        fuels=read.fuels,
        used_by=read.used_by,
        sources=read.sources,
        details=details or {},
    )
    panels = _assumption_panels(technologies, ctx)
    if not panels:
        msg = "the cost data provides none of the charted quantities"
        raise FigureTemplateError(msg)
    rows = _pack_rows(panels)
    row_height = _ROW_HEIGHT if len(rows) <= _ROWS_BEFORE_DENSE else _ROW_HEIGHT_DENSE
    # The horizon legend, when there is one, sits above the first row.
    top_pad = 16 if ctx.single else 40
    datasets.update(_extra_datasets(technologies, ctx))

    layout = _Layout()
    row_top = top_pad
    for row_panels in rows:
        slots = [len(p.techs) for p in row_panels]
        usable = 96.0 - _PANEL_GAP * (len(row_panels) - 1)
        shares = [s / sum(slots) for s in slots]
        if len(shares) > 1:
            shares = [max(s, _PANEL_MIN_SHARE) for s in shares]
            shares = [s / sum(shares) for s in shares]
        widths = [usable * share for share in shares]
        this_height = row_height + _row_extra_height(row_panels, widths)
        left = 2.0
        for panel, width in zip(row_panels, widths, strict=True):
            _add_panel(
                layout,
                panel=panel,
                ctx=ctx,
                left=left,
                width=width,
                row_top=row_top,
                row_height=this_height,
            )
            left += width + _PANEL_GAP
        row_top += this_height + _ROW_GAP
    option: dict[str, Any] = {
        "title": layout.titles,
        "grid": layout.grids,
        "xAxis": layout.x_axes,
        "yAxis": layout.y_axes,
        "dataset": [{"id": ds_id} for ds_id in datasets],
        "tooltip": {**_BAR_TOOLTIP},
        "series": layout.series,
    }
    if not ctx.single:
        option["legend"] = _horizon_legend(ctx.horizons)
    return _finish(option, datasets, height=_height(row_top - _ROW_GAP))


# ── dispatch ──────────────────────────────────────────────────────────────

_MODELS: dict[str, type[BaseModel]] = {
    "grouped_bars": GroupedBarsData,
    "stacked_bars": StackedBarsData,
    "energy_balance": EnergyBalanceData,
    "sankey": SankeyData,
    "capacity_map": CapacityMapData,
    "conversion_graph": ConversionGraphData,
}


def draw(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """The figure of one template kind over a JSON payload.

    A payload that does not fit the kind raises `FigureTemplateError` with
    pydantic's field-level messages, the shape a retrying model can act on.
    """
    model = _MODELS.get(kind)
    if model is None:
        msg = f"unknown figure kind {kind!r}; one of {', '.join(KINDS)}"
        raise FigureTemplateError(msg)
    try:
        payload = model.model_validate(data)
    except ValidationError as exc:
        lines = [
            f"{'.'.join(str(p) for p in err['loc']) or 'data'}: {err['msg']}"
            for err in exc.errors()
        ]
        msg = f"{kind} data rejected:\n" + "\n".join(lines)
        raise FigureTemplateError(msg) from exc
    if kind == "grouped_bars":
        return grouped_bars(payload)  # type: ignore[arg-type]
    if kind == "stacked_bars":
        return stacked_bars(payload)  # type: ignore[arg-type]
    if kind == "energy_balance":
        return energy_balance(payload)  # type: ignore[arg-type]
    if kind == "sankey":
        return sankey(payload)  # type: ignore[arg-type]
    if kind == "capacity_map":
        return capacity_map(payload)  # type: ignore[arg-type]
    return conversion_graph(payload)  # type: ignore[arg-type]
