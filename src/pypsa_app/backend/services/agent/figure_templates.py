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
from typing import TYPE_CHECKING, Any, Literal, cast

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
    "grouped_bars", "stacked_bars", "energy_balance", "sankey", "capacity_map"
]
KINDS: tuple[str, ...] = (
    "grouped_bars",
    "stacked_bars",
    "energy_balance",
    "sankey",
    "capacity_map",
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


# ── assumptions ───────────────────────────────────────────────────────────

# The quantities the assumptions chart draws: dataset column, panel title
# with its unit, the prepared table's value column, and the `has_<attr>`
# column that says whether the raw data provided it (a fill value draws no
# bar). Investment is split by its unit so per-kW and per-kWh never share an
# axis.
_ASSUMPTION_PANELS: tuple[tuple[str, str, str, str, str], ...] = (
    ("capex_eur_per_kw", "Investment", "EUR/kW", "investment", "has_investment"),
    ("capex_eur_per_kwh", "Storage", "EUR/kWh", "investment", "has_investment"),
    ("efficiency", "Efficiency", "per unit", "efficiency", "has_efficiency"),
    ("lifetime_years", "Lifetime", "years", "lifetime", "has_lifetime"),
    ("fuel_eur_per_mwh_th", "Fuel cost", "EUR/MWh th", "fuel", "has_fuel"),
)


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


def assumptions(
    tables: dict[int, pd.DataFrame], technologies: list[str]
) -> dict[str, Any]:
    """Horizontal grouped bars, one panel per quantity, one technology axis.

    Panels sit side by side over the same technology list (names on the
    leftmost only), the unit rides in the panel title, one series per
    planning horizon takes the scenario palette. A quantity the cost data
    does not provide for a technology draws no bar, and a panel with no
    provided value at all is dropped.
    """
    columns = [
        "technology",
        *(key for key, _t, _u, _v, _h in _ASSUMPTION_PANELS),
        "source",
    ]
    datasets: dict[str, Any] = {}
    present = dict.fromkeys((key for key, _t, _u, _v, _h in _ASSUMPTION_PANELS), False)
    for horizon, table in tables.items():
        rows: list[list[Any]] = []
        for tech in technologies:
            row = table.loc[tech] if tech in table.index else None
            values: list[Any] = []
            for key, _title, _unit, value_col, has_col in _ASSUMPTION_PANELS:
                value = None if row is None else _cell(row, value_col, has_col)
                if key.startswith("capex"):
                    storage = row is not None and _is_storage_unit(
                        row.get("investment_unit")
                    )
                    if storage != key.endswith("kwh"):
                        value = None
                    elif value is not None:
                        value = value / 1e3
                if key == "fuel_eur_per_mwh_th" and not value:
                    value = None
                present[key] = present[key] or value is not None
                values.append(value)
            source = "" if row is None else str(row.get("source") or "")
            rows.append([tech, *values, source])
        datasets[f"h{horizon}"] = _dataset(columns, rows)
    panels = [p for p in _ASSUMPTION_PANELS if present[p[0]]]
    if not panels:
        msg = "the cost data provides none of the charted quantities"
        raise FigureTemplateError(msg)

    horizons = [str(h) for h in tables]
    n_panels = len(panels)
    longest = max((len(t) for t in technologies), default=8)
    label_frac = min(0.30, 0.06 + 0.011 * longest)
    gap = 0.035
    usable = 0.97 - 0.015 - label_frac - gap * (n_panels - 1)
    width = usable / n_panels
    grids: list[dict[str, Any]] = []
    x_axes: list[dict[str, Any]] = []
    y_axes: list[dict[str, Any]] = []
    titles: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    left = 0.015
    for index, (key, title, unit, _v, _h) in enumerate(panels):
        first = index == 0
        plot_left = left + (label_frac if first else 0.0)
        grids.append(
            {
                "left": f"{plot_left * 100:.2f}%",
                "width": f"{width * 100:.2f}%",
                "top": 64,
                "bottom": 28,
                "containLabel": False,
            }
        )
        x_axes.append(
            {
                "type": "value",
                "gridIndex": index,
                "axisLabel": {**_AXIS_LABEL, "fontSize": 10},
                "splitLine": {"lineStyle": {"opacity": 0.4}},
                "scale": False,
                "min": 0,
            }
        )
        y_axes.append(
            {
                "type": "category",
                "gridIndex": index,
                "data": technologies,
                "inverse": True,
                "axisLabel": {"show": first, "fontSize": 11},
                "axisTick": {"show": first, "alignWithLabel": True},
                "axisLine": {"show": True, "onZero": False},
            }
        )
        titles.append(
            {
                "text": title,
                "subtext": unit,
                "left": f"{plot_left * 100:.2f}%",
                "top": 22,
                "itemGap": 0,
                "textStyle": _PANEL_TITLE_STYLE,
                "subtextStyle": {"fontSize": 10},
            }
        )
        series.extend(
            {
                "type": "bar",
                "name": horizon,
                "datasetId": f"h{horizon}",
                "xAxisIndex": index,
                "yAxisIndex": index,
                "barMaxWidth": 14,
                "barGap": "10%",
                "barCategoryGap": "35%",
                "itemStyle": {
                    "color": SCENARIO_PALETTE[h_index % len(SCENARIO_PALETTE)]
                },
                "encode": {"y": "technology", "x": key},
            }
            for h_index, horizon in enumerate(horizons)
        )
        left = plot_left + width + gap
    option: dict[str, Any] = {
        "title": titles,
        "grid": grids,
        "xAxis": x_axes,
        "yAxis": y_axes,
        "dataset": [{"id": ds_id} for ds_id in datasets],
        "legend": {**_LEGEND, "data": horizons},
        "tooltip": {**_BAR_TOOLTIP},
        "series": series,
    }
    height = _height(96 + len(technologies) * (10 + 9 * len(horizons)))
    return _finish(option, datasets, height=height)


# ── dispatch ──────────────────────────────────────────────────────────────

_MODELS: dict[str, type[BaseModel]] = {
    "grouped_bars": GroupedBarsData,
    "stacked_bars": StackedBarsData,
    "energy_balance": EnergyBalanceData,
    "sankey": SankeyData,
    "capacity_map": CapacityMapData,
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
    return capacity_map(payload)  # type: ignore[arg-type]
