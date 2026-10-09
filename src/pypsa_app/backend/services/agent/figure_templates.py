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
import itertools
import json
import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

import networkx as nx
from pydantic import BaseModel, Field, ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.figures.spec import (
    MAX_HEIGHT,
    MAX_SERIES,
    MIN_HEIGHT,
    validate_figure,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import pandas as pd

FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024

Kind = Literal[
    "grouped_bars",
    "stacked_bars",
    "cost_breakdown",
    "cost_treemap",
    "energy_balance",
    "sankey",
    "capacity_map",
    "conversion_graph",
    "emission_pathways",
    "duration_curves",
    "time_series",
]
KINDS: tuple[str, ...] = (
    "grouped_bars",
    "stacked_bars",
    "cost_breakdown",
    "cost_treemap",
    "energy_balance",
    "sankey",
    "capacity_map",
    "conversion_graph",
    "emission_pathways",
    "duration_curves",
    "time_series",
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

# The house legend sits below the chart, plain (never paged), one row per
# line of swatches it needs. A template reserves no room for it: the client
# knows the card's width, so `bindFigure` (`legend-layout.ts`) counts the
# rows, pushes every box with a numeric `bottom` (grids, sliders, the geo,
# a graph) up by their height and grows the figure by the same amount.
_LEGEND_STYLE: dict[str, Any] = {
    "icon": "roundRect",
    "itemWidth": 12,
    "itemHeight": 12,
    "itemGap": 14,
}
_LEGEND: dict[str, Any] = {**_LEGEND_STYLE, "bottom": 0, "left": 0, "type": "plain"}
# A legend that stays above the chart (a short key the layout below depends
# on: the graph's sectors, the assumptions' horizons); its room is reserved
# by the template that uses it.
_LEGEND_TOP: dict[str, Any] = {**_LEGEND_STYLE, "top": 0, "left": 0, "type": "scroll"}
_GRID: dict[str, Any] = {
    "left": 8,
    "right": 24,
    "top": 24,
    "bottom": 8,
    "containLabel": True,
}
# `containLabel` reserves room for tick labels, not for a value axis' name
# running along it, so a chart with a vertical value axis gets this margin.
_AXIS_NAME_MARGIN = 44
_AXIS_LABEL: dict[str, Any] = {"hideOverlap": True}
_BAR_TOOLTIP: dict[str, Any] = {"trigger": "axis", "axisPointer": {"type": "shadow"}}
_LINE_TOOLTIP: dict[str, Any] = {
    "trigger": "axis",
    "axisPointer": {"type": "cross", "animation": False},
}
# A mid grey that reads on the light and the dark theme: history lines,
# zero lines, the mark labels of the line charts.
_NEUTRAL = "#6b7280"
# A duration curve is resampled to this many quantile points, so a year of
# hourly prices costs the figure 400 rows, not 8760, and every series shares
# one x grid whatever its snapshot resolution.
_CURVE_POINTS = 400
# Past this many snapshots a time series gets the zoom slider as well.
_SLIDER_ABOVE = 1000
# A line needs two points; so does a duration curve or an emission history.
_MIN_POINTS = 2
# An emission chart spanning at least this many years ticks every decade.
_DECADE_TICKS_ABOVE = 40
# The stretch of history that decides whether it rises or falls into today.
_LABEL_TREND_YEARS = 10
_BAR_MAX_WIDTH = 40
_PANEL_TITLE_STYLE: dict[str, Any] = {"fontSize": 12, "fontWeight": "normal"}

# Past this many categories, or with a label this long, bars go horizontal.
_HORIZONTAL_ABOVE = 6
_LONG_LABEL = 18
# Grouped bars with several series: the groups and the series a reader
# compares; a handful of planning horizons may still be groups, a run of
# months never is. Stacked bars over periods stop at two years of months.
_MAX_GROUPS = 12
_MAX_GROUP_SERIES = 6
_MAX_PERIOD_GROUPS = _HORIZONTAL_ABOVE
_MAX_PERIODS = 24
# A category that reads as a period: a month, a date, a year, a clock time,
# a quarter or a week. No half-year "H1"/"H2": that is hydrogen.
_PERIOD_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b"
    r"|\d{4}-\d{2}"
    r"|^\s*(19|20)\d{2}\s*$"
    r"|\b\d{1,2}:\d{2}\b"
    r"|\bq[1-4]\b"
    r"|\b(week|w)\s?\d{1,2}\b",
    re.IGNORECASE,
)
# A colour the model chooses reads on both themes inside this lightness
# band (CIE L*), and two of them stay apart by at least this CIE76 distance.
_COLOUR_L_MIN = 25.0
_COLOUR_L_MAX = 82.0
_COLOUR_MIN_DISTANCE = 12.0
_HEX_COLOUR = r"^#[0-9a-fA-F]{6}$"
# sRGB companding and the Lab cube-root cutoffs of the CIE conversion.
_SRGB_LINEAR_BELOW = 0.04045
_LAB_LINEAR_BELOW = 0.008856
# A cost breakdown keeps scenario order, so it stays vertical longer than a
# sorted chart: past this many scenarios, or with a long name, it flips.
_COST_HORIZONTAL_ABOVE = 12
_COST_UNIT = "bn EUR/a"
# Treemap: the breadcrumb strip, the sector header band, the smallest cell
# drawn (px²; anything smaller is a sliver the hover cannot reach) and the
# root crumb of a tree whose scenario is not named.
_TREEMAP_BREADCRUMB = 22
_TREEMAP_HEADER = 22
_TREEMAP_VISIBLE_MIN = 120
_TREEMAP_ROOT = "Total"
# With revenues the tree splits into two titled panels, each with its own
# breadcrumb and scale: the title band, the gap between them, the titles.
_TREEMAP_TITLE = 22
_TREEMAP_PANEL_GAP = 16
_TREEMAP_COST_TITLE = "Cost"
_TREEMAP_REVENUE_TITLE = "Revenues"
_MAX_SNAPSHOTS = 4000
_BASEMAP_RESOURCE = "basemaps/europe_countries.json"
_COORD_DECIMALS = 3


class FigureTemplateError(DomainError):
    """The data could not be drawn. Client- and model-facing."""

    status_code = 422


@dataclass(frozen=True)
class Drawn:
    """A template's figure plus what the builder did to the data on the way.

    `notes` are facts for the caller (a unit scaled, a flat series, few
    points), never the guidance text: that comes from `GUIDANCE` by kind.
    """

    figure: dict[str, Any]
    notes: list[str] = field(default_factory=list)


# ── payloads ──────────────────────────────────────────────────────────────


class NamedSeries(BaseModel):
    """One series: its id (a scenario or a carrier) and a value per category.

    `variant` is the network or scenario a series belongs to where one chart
    compares several: a line chart keeps the colour for the quantity (the
    name) and tells variants apart by line style. `colour` is the colour
    chosen for the quantity, checked by `_check_colours`.
    """

    name: str = Field(min_length=1)
    data: list[float | None]
    variant: str | None = None
    # A colour chosen for the series' meaning (`#rrggbb`); absent, a carrier
    # id is coloured by the client's registry and anything else takes the
    # scenario palette. Every series of a chart carries one, or none does.
    colour: str | None = Field(default=None, pattern=_HEX_COLOUR)


class GroupedBarsData(BaseModel):
    """Categories (carrier ids) with one series per scenario, in scenario order.

    `colour_by` "series" paints each series in the scenario palette;
    "category" paints every bar in its carrier's colour and tells the series
    apart by shading (the first full, the later ones fading), the way a
    brownfield and a model-investment bar of one carrier read as one
    technology in two states.
    """

    categories: list[str] = Field(min_length=1)
    series: list[NamedSeries] = Field(min_length=1)
    unit: str = Field(min_length=1)
    colour_by: Literal["series", "category"] = "series"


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
    # Colours by supply or withdrawal name for the areas that are no carrier
    # (a use, a sector); the rest stay with the client's registry.
    colours: dict[str, str] | None = None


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


class Pathway(BaseModel):
    """Yearly values of one emission pathway: the history, or one projection."""

    name: str = Field(min_length=1)
    years: list[int] = Field(min_length=1)
    data: list[float]


class EmissionPathwaysData(BaseModel):
    """A region's emissions to date and its projections from the last data year on."""

    region: str | None = None
    history: Pathway
    projections: list[Pathway] = Field(default_factory=list)
    unit: str = "MtCO2"


class DurationCurvesData(BaseModel):
    """One series per bus or scenario of unsorted values (marginal prices, load).

    The template sorts each series descending itself.
    """

    series: list[NamedSeries] = Field(min_length=1)
    unit: str = "EUR/MWh"


class Band(BaseModel):
    """A range around a time series: the daily minimum and maximum around a mean."""

    low: list[float | None]
    high: list[float | None]


class TimeSeriesData(BaseModel):
    """One line per bus or scenario over snapshots, with optional ranges."""

    snapshots: list[str] = Field(min_length=2)
    series: list[NamedSeries] = Field(min_length=1)
    bands: dict[str, Band] = Field(default_factory=dict)
    unit: str = "EUR/MWh"


class CostBreakdownData(BaseModel):
    """Total system cost per scenario, decomposed into carrier components.

    `components` stack in the given order, one value per scenario (negative
    for a revenue); `scenarios` keep their order exactly, never sorted.
    """

    scenarios: list[str] = Field(min_length=1)
    components: list[NamedSeries] = Field(min_length=1)
    unit: str = Field(default=_COST_UNIT, min_length=1)


class CostItem(BaseModel):
    """One cost component: a carrier id, the sector it serves, its cost."""

    name: str = Field(min_length=1)
    sector: str | None = None
    value: float


class CostTreemapData(BaseModel):
    """One scenario's cost as sectors of carriers."""

    items: list[CostItem] = Field(min_length=1)
    unit: str = Field(default=_COST_UNIT, min_length=1)
    colour_by: Literal["carrier", "sector"] = "carrier"
    # Names the breadcrumb's root crumb (the series name).
    scenario: str | None = None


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


def _looks_like_period(label: str) -> bool:
    """Whether one category reads as a period rather than a thing."""
    return _PERIOD_RE.search(label) is not None


def _period_categories(categories: list[str]) -> bool:
    """Whether the categories are periods: more than half read as one."""
    return sum(map(_looks_like_period, categories)) * 2 > len(categories)


def _lab(colour: str) -> tuple[float, float, float]:
    """CIE L*a*b* (D65) of a `#rrggbb` colour."""
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= _SRGB_LINEAR_BELOW else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    r, g, b = linear
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > _LAB_LINEAR_BELOW else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _delta_e(one: str, other: str) -> float:
    """CIE76 distance between two `#rrggbb` colours."""
    return math.dist(_lab(one), _lab(other))


def _check_colours(
    pairs: list[tuple[str, str | None]], *, partial_ok: bool = False
) -> None:
    """Refuse a set of chosen colours a reader cannot use: some series
    coloured and some not (unless the rest are carriers the client colours,
    `partial_ok`), a colour too pale or too dark for one of the themes, or
    two colours too alike to tell apart."""
    given = [(name, colour) for name, colour in pairs if colour]
    if not given:
        return
    if not partial_ok and len(given) != len(pairs):
        msg = f"colour every series or none: {len(given)} of {len(pairs)} carry one"
        raise FigureTemplateError(msg)
    for name, colour in given:
        lightness = _lab(colour)[0]
        if lightness > _COLOUR_L_MAX:
            msg = f"{colour} for {name!r} is too pale to read on the light theme"
            raise FigureTemplateError(msg)
        if lightness < _COLOUR_L_MIN:
            msg = f"{colour} for {name!r} is too dark to read on the dark theme"
            raise FigureTemplateError(msg)
    for (name, colour), (other_name, other) in itertools.combinations(given, 2):
        if colour.lower() != other.lower() and _delta_e(colour, other) < (
            _COLOUR_MIN_DISTANCE
        ):
            msg = (
                f"{colour} for {name!r} and {other} for {other_name!r} are too "
                "alike to tell apart"
            )
            raise FigureTemplateError(msg)


def _series_colours(
    series: list[NamedSeries], *, partial_ok: bool = False
) -> dict[str, str]:
    """The chosen colour by series name, checked; a name in several variants
    must carry one colour. Empty when no series is coloured. `partial_ok`
    for the kinds whose uncoloured series are carriers the client colours."""
    by_name: dict[str, str | None] = {}
    for entry in series:
        if entry.name in by_name and by_name[entry.name] != entry.colour:
            msg = f"series {entry.name!r} carries two colours; one per name"
            raise FigureTemplateError(msg)
        by_name.setdefault(entry.name, entry.colour)
    _check_colours(list(by_name.items()), partial_ok=partial_ok)
    return {name: colour for name, colour in by_name.items() if colour}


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


def _time_axis() -> dict[str, Any]:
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


def _value_axis(unit: str) -> dict[str, Any]:
    """A vertical value axis with the unit rotated along its middle."""
    return {
        "type": "value",
        "name": unit,
        "nameLocation": "middle",
        "nameGap": 40,
        "splitLine": {"lineStyle": {"opacity": 0.4}},
    }


def _bar_height(n_categories: int, bars_per_category: int, *, horizontal: bool) -> int:
    if not horizontal:
        return 360
    return _height(80 + n_categories * (10 + 9 * bars_per_category))


# ── grouped bars ──────────────────────────────────────────────────────────


def _shade_legend(names: list[str]) -> dict[str, Any]:
    """Grey swatches fading like the series they stand for."""
    return {
        **_LEGEND,
        "data": [
            {
                "name": name,
                "itemStyle": {
                    "color": _HORIZON_SWATCH,
                    "opacity": _horizon_opacity(index, len(names)),
                },
            }
            for index, name in enumerate(names)
        ],
    }


BARS_GUIDANCE = """\
Bar chart guidance. Bars compare categories (carriers, regions, scenarios),
never periods: months, days, hours or years belong on a time axis, as
time_series (at most six lines) or energy_balance stacked areas. The one
bar shape over periods is stacked_bars in period order, at most 24
periods, and only when the composition of each period is the question and
a line chart cannot show it. Grouped bars carry at most twelve groups and
six series; more is summed into fewer categories or stacked. A category
axis is sorted by size, so it never holds a sequence.
"""


def _check_grouped_shape(data: GroupedBarsData) -> None:
    """Refuse the grouped charts a reader cannot compare: periods as groups,
    too many groups with several series, too many series."""
    count = len(data.categories)
    if count > _MAX_PERIOD_GROUPS and _period_categories(data.categories):
        sample = ", ".join(data.categories[:3])
        msg = (
            f"{count} categories read as periods ({sample}, ...); time goes on "
            "a time axis: draw time_series (at most six lines) or energy_balance "
            "stacked areas, or, when bars are what the question needs, "
            "stacked_bars over the periods in order"
        )
        raise FigureTemplateError(msg)
    if len(data.series) > 1 and count > _MAX_GROUPS:
        msg = (
            f"{count} groups of {len(data.series)} bars is more than a reader "
            f"compares; at most {_MAX_GROUPS} groups with several series: sum "
            "the categories, or stack them"
        )
        raise FigureTemplateError(msg)
    if len(data.series) > _MAX_GROUP_SERIES:
        msg = (
            f"{len(data.series)} series is over the {_MAX_GROUP_SERIES} bars a "
            "group carries; stack them, or keep one series per network"
        )
        raise FigureTemplateError(msg)


def grouped_bars(data: GroupedBarsData) -> dict[str, Any]:
    """Bars per category, one series per scenario in scenario order.

    Many or long categories flip the chart horizontal, sorted by the first
    series so the biggest sits on top. A single series, or `colour_by`
    "category", colours each bar by its category (the client resolves
    carrier colours per item), several series then telling apart by
    shading; otherwise the series take their chosen colours, or the
    scenario palette in order. Periods as groups are refused: time goes
    on a time axis.
    """
    _check_lengths(data.series, len(data.categories), "categories")
    _check_grouped_shape(data)
    colours = _series_colours(data.series)
    if colours and data.colour_by == "category":
        msg = "colour_by 'category' paints bars by carrier; drop the series colours"
        raise FigureTemplateError(msg)
    horizontal = _goes_horizontal(data.categories)
    order = list(range(len(data.categories)))
    if horizontal:
        first = data.series[0].data
        order.sort(key=lambda i: -(first[i] or 0.0))
    categories = [data.categories[i] for i in order]
    single = len(data.series) == 1
    by_category = single or data.colour_by == "category"
    series: list[dict[str, Any]] = []
    for index, entry in enumerate(data.series):
        values = [entry.data[i] for i in order]
        item: dict[str, Any] = {
            "type": "bar",
            "name": entry.name,
            "barMaxWidth": _BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
        }
        if by_category:
            item["colorBy"] = "data"
            item["data"] = [
                {"name": c, "value": v} for c, v in zip(categories, values, strict=True)
            ]
            if not single:
                item["itemStyle"] = {
                    "opacity": _horizon_opacity(index, len(data.series))
                }
        else:
            item["data"] = values
            item["itemStyle"] = {
                "color": colours.get(
                    entry.name, SCENARIO_PALETTE[index % len(SCENARIO_PALETTE)]
                )
            }
        series.append(item)
    x_axis, y_axis = _bar_axes(categories, data.unit, horizontal=horizontal)
    grid = _GRID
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
        names = [s.name for s in data.series]
        option["legend"] = (
            _shade_legend(names) if by_category else {**_LEGEND, "data": names}
        )
    return _finish(
        option,
        {},
        height=_bar_height(len(categories), len(data.series), horizontal=horizontal),
    )


# ── stacked bars ──────────────────────────────────────────────────────────


def stacked_bars(data: StackedBarsData) -> dict[str, Any]:
    """One stack per category (a region), one series per carrier, biggest first.

    Categories that read as periods (months, hours) keep their order and
    stay vertical, time running left to right, at most `_MAX_PERIODS` of
    them. A series carries its chosen colour where given; otherwise the
    client colours it as a carrier.
    """
    _check_lengths(data.series, len(data.categories), "categories")
    if len(data.series) > MAX_SERIES:
        msg = (
            f"{len(data.series)} series exceed the {MAX_SERIES} a figure can "
            "carry; fold the smallest into 'other'"
        )
        raise FigureTemplateError(msg)
    colours = _series_colours(data.series, partial_ok=True)
    periods = _period_categories(data.categories)
    if periods and len(data.categories) > _MAX_PERIODS:
        msg = (
            f"{len(data.categories)} periods is more than bars carry (at most "
            f"{_MAX_PERIODS}); draw time_series or energy_balance instead"
        )
        raise FigureTemplateError(msg)
    if periods:
        order = list(range(len(data.categories)))
    else:
        totals = [
            sum(s.data[i] or 0.0 for s in data.series)
            for i in range(len(data.categories))
        ]
        order = sorted(range(len(data.categories)), key=lambda i: -totals[i])
    categories = [data.categories[i] for i in order]
    horizontal = not periods and _goes_horizontal(categories)
    series: list[dict[str, Any]] = []
    for entry in data.series:
        item: dict[str, Any] = {
            "type": "bar",
            "name": entry.name,
            "stack": "total",
            "barMaxWidth": _BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
            "data": [entry.data[i] for i in order],
        }
        if entry.name in colours:
            item["itemStyle"] = {"color": colours[entry.name]}
        series.append(item)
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


# ── cost breakdown ────────────────────────────────────────────────────────

# The most of a scenario's cost a residual "other" component may carry: a
# breakdown whose biggest block is the fold-up shows nothing.
_OTHER_SHARE_MAX = 0.15


def _is_residual(name: str) -> bool:
    return name.strip().lower().startswith("other")


def _check_other_share(data: CostBreakdownData) -> None:
    """Refuse a breakdown whose residual component dwarfs the named ones."""
    residual = [c for c in data.components if _is_residual(c.name)]
    if not residual:
        return
    for index, scenario in enumerate(data.scenarios):
        total = sum(abs(c.data[index] or 0.0) for c in data.components)
        folded = sum(abs(c.data[index] or 0.0) for c in residual)
        if total > 0 and folded / total > _OTHER_SHARE_MAX:
            share = round(100 * folded / total)
            msg = (
                f"{residual[0].name!r} carries {share}% of {scenario!r}'s cost; "
                "keep every carrier of size as its own component and fold only "
                "the small ones (below about one percent) into 'other'"
            )
            raise FigureTemplateError(msg)


def cost_breakdown(data: CostBreakdownData) -> dict[str, Any]:
    """One stack per scenario, one series per carrier, scenario order kept.

    Unlike `stacked_bars` nothing is sorted: the scenarios are the study's
    cases in the order given (a sweep reads left to right), the carriers
    stack in payload order. Series are named by carrier id and carry no
    colour unless one was chosen, so the client colours them from its
    registry. A revenue is a
    negative value; ECharts stacks it below zero on its own. The tooltip
    triggers per item: an axis hover over forty carriers would list them all.
    """
    _check_lengths(data.components, len(data.scenarios), "scenarios")
    if len(data.components) > MAX_SERIES:
        msg = (
            f"{len(data.components)} components exceed the {MAX_SERIES} series "
            "a figure can carry; fold only the smallest carriers into 'other'"
        )
        raise FigureTemplateError(msg)
    _check_other_share(data)
    colours = _series_colours(data.components, partial_ok=True)
    horizontal = len(data.scenarios) > _COST_HORIZONTAL_ABOVE or any(
        len(s) > _LONG_LABEL for s in data.scenarios
    )
    series: list[dict[str, Any]] = []
    for entry in data.components:
        item: dict[str, Any] = {
            "type": "bar",
            "name": entry.name,
            "stack": "cost",
            "barMaxWidth": _BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
            "data": list(entry.data),
        }
        if entry.name in colours:
            item["itemStyle"] = {"color": colours[entry.name]}
        series.append(item)
    x_axis, y_axis = _bar_axes(data.scenarios, data.unit, horizontal=horizontal)
    option: dict[str, Any] = {
        "grid": {**_GRID, "bottom": _AXIS_NAME_MARGIN}
        if horizontal
        else {**_GRID, "left": _AXIS_NAME_MARGIN},
        "legend": {**_LEGEND, "data": [s.name for s in data.components]},
        "xAxis": x_axis,
        "yAxis": y_axis,
        "tooltip": {"trigger": "item"},
        "series": series,
    }
    return _finish(
        option,
        {},
        height=_bar_height(len(data.scenarios), 1, horizontal=horizontal),
    )


# ── energy balance over time ──────────────────────────────────────────────


def _balance_colours(data: EnergyBalanceData) -> dict[str, str]:
    """The chosen colours of the balance's areas, checked; a name that is
    neither a supply nor a withdrawal is refused."""
    colours = data.colours or {}
    names = [*data.supply, *data.withdrawal]
    for name, colour in colours.items():
        if name not in names:
            msg = f"colours names {name!r}, which is neither a supply nor a withdrawal"
            raise FigureTemplateError(msg)
        if re.match(_HEX_COLOUR, colour) is None:
            msg = f"colours[{name!r}] must be a #rrggbb colour, not {colour!r}"
            raise FigureTemplateError(msg)
    _check_colours([(name, colours.get(name)) for name in names], partial_ok=True)
    return colours


# An area under this share of its own stack's total (supply against the
# supply total, withdrawal against the withdrawal total) is left out of the
# chart and its legend, never folded: a line of noise reads as nothing.
MIN_AREA_SHARE = 0.005
# Room between the two grids for the shared time axis labels.
_BALANCE_GAP = 28
_BALANCE_TOP = 24
_BALANCE_HEIGHT = 460

ENERGY_BALANCE_GUIDANCE = """\
Energy balance guidance. Supply stacks above the time axis, withdrawal
below it, both given positive; a carrier that does both (a store, a
battery, a pumped-hydro plant) sits in both dicts under one name and the
legend lists it once. An area under 0.5% of its own side's total is left
out of the chart and the legend, and the notes say which: name them in a
bullet when it matters, never redraw to force them in. Pass what the
question is about, not every carrier the network holds.
"""


def kept_areas(
    areas: Mapping[str, Sequence[float | None]],
) -> tuple[list[str], list[str]]:
    """The names of `areas` at or above `MIN_AREA_SHARE` of their summed total,
    in the given order, and those under it; all of them under it when the
    side sums to nothing at all."""
    totals = {name: sum(v or 0.0 for v in values) for name, values in areas.items()}
    whole = sum(abs(t) for t in totals.values())
    if whole <= 0:
        return [], list(areas)
    cutoff = MIN_AREA_SHARE * whole
    kept = [name for name, total in totals.items() if abs(total) >= cutoff]
    return kept, [name for name in areas if name not in kept]


def _left_out_note(side: str, names: list[str]) -> str:
    return f"left out under {MIN_AREA_SHARE:.1%} of {side}: {', '.join(names)}"


def energy_balance(data: EnergyBalanceData) -> Drawn:
    """Supply stacked above a shared time axis, withdrawal stacked below it.

    Two grids: the top holds the supply stack, the bottom the withdrawal
    stack on an inverted axis so it hangs from the shared axis, whose labels
    sit in the gap between them. One crosshair spans both, one slider zooms
    both. Both grids are sized in pixels, never as a share of the canvas: a
    client that grows the card for a wrapped legend lifts the lower grid's
    `bottom` by the same amount, which keeps a pixel rect and would squash a
    percentage one. The bottom grid is dropped when there is no withdrawal.
    An area under `MIN_AREA_SHARE` of its own side's total is left out, with
    a note naming it. A name on both sides is one carrier drawn twice, so
    the dataset keeps a column per side and the legend one entry. An area
    named in `colours` takes that colour; the rest are carriers the client
    colours.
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
    colours = _balance_colours(data)
    supply, dropped_supply = kept_areas(data.supply)
    withdrawal, dropped_withdrawal = kept_areas(data.withdrawal)
    if not supply:
        msg = "every supply area is zero; nothing to stack"
        raise FigureTemplateError(msg)
    notes: list[str] = []
    if dropped_supply:
        notes.append(_left_out_note("supply", dropped_supply))
    if dropped_withdrawal:
        notes.append(_left_out_note("withdrawal", dropped_withdrawal))
    columns = [
        "snapshot",
        *(f"supply:{c}" for c in supply),
        *(f"withdrawal:{c}" for c in withdrawal),
    ]
    rows = [
        [
            data.snapshots[i],
            *(data.supply[c][i] for c in supply),
            *(data.withdrawal[c][i] for c in withdrawal),
        ]
        for i in range(count)
    ]

    def area(name: str, stack: str, grid: int) -> dict[str, Any]:
        item: dict[str, Any] = {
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
            "encode": {"x": "snapshot", "y": f"{stack}:{name}"},
        }
        if name in colours:
            item["itemStyle"] = {"color": colours[name]}
            item["lineStyle"]["color"] = colours[name]
            item["areaStyle"]["color"] = colours[name]
        return item

    two = bool(withdrawal)
    series = [area(c, "supply", 0) for c in supply] + [
        area(c, "withdrawal", 1) for c in withdrawal
    ]
    legend_names = [*supply, *(c for c in withdrawal if c not in supply)]
    time_axis = _time_axis()
    value_axis = _value_axis(data.unit)
    slider_bottom = 12
    slider_height = 22
    option: dict[str, Any] = {
        "dataset": [{"id": "balance"}],
        "legend": {**_LEGEND, "data": legend_names},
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
        height = _BALANCE_HEIGHT
        grid_height = (height - _BALANCE_TOP - grid_bottom - _BALANCE_GAP) // 2
        option["grid"] = [
            {
                "left": _AXIS_NAME_MARGIN,
                "right": 24,
                "top": _BALANCE_TOP,
                "height": grid_height,
                "containLabel": True,
            },
            {
                "left": _AXIS_NAME_MARGIN,
                "right": 24,
                "top": _BALANCE_TOP + grid_height + _BALANCE_GAP,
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
    else:
        option["grid"] = {**_GRID, "left": _AXIS_NAME_MARGIN, "bottom": grid_bottom}
        option["xAxis"] = time_axis
        option["yAxis"] = value_axis
        height = 360
    figure = _finish(option, {"balance": _dataset(columns, rows)}, height=height)
    return Drawn(figure, notes)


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


LEAK_NODES = frozenset({"curtailment", "losses"})
_STORAGE_SUFFIXES = (" charging", " discharging")
# A zero-width space starts every spacer name: never a carrier id.
_SPACER_PREFIX = "\u200b"


def _is_leak(name: str) -> bool:
    return name.lower() in LEAK_NODES


def _is_storage_half(name: str) -> bool:
    return name.lower().endswith(_STORAGE_SUFFIXES)


def _depths(nodes: list[str], links: list[SankeyLink]) -> dict[str, int]:
    """Each node's column: the longest path from a source, as ECharts lays it
    out, a source itself right before its nearest target; every sink in the
    last column (its `justify`), except a leak sink (curtailment, losses),
    which sits right after the deepest of its sources.
    """
    incoming: dict[str, list[str]] = {n: [] for n in nodes}
    outgoing: dict[str, list[str]] = {n: [] for n in nodes}
    for link in links:
        outgoing[link.source].append(link.target)
        incoming[link.target].append(link.source)
    depth = dict.fromkeys(nodes, 0)
    indegree = {n: len(incoming[n]) for n in nodes}
    frontier = [n for n in nodes if indegree[n] == 0]
    while frontier:
        nxt: list[str] = []
        for node in frontier:
            for target in outgoing[node]:
                depth[target] = max(depth[target], depth[node] + 1)
                indegree[target] -= 1
                if indegree[target] == 0:
                    nxt.append(target)
        frontier = nxt
    # A node nothing feeds sits right before its nearest target, not in the
    # first column with a ribbon jumping the columns between (a fossil gas
    # supply beside the gas bus that biogas reaches through an upgrader); a
    # leak it also feeds does not hold it back, since the leak follows it.
    for node in nodes:
        targets = [t for t in outgoing[node] if not _is_leak(t)] or outgoing[node]
        if not incoming[node] and targets:
            depth[node] = max(0, min(depth[t] for t in targets) - 1)
    last = max(depth.values(), default=0)
    for node in nodes:
        if outgoing[node]:
            continue
        if _is_leak(node) and incoming[node]:
            depth[node] = min(last, max(depth[s] for s in incoming[node]) + 1)
        else:
            depth[node] = last
    return depth


def _column_order(names: list[str]) -> list[str]:
    """Data order, then the leak nodes, then a store's halves: a charging
    sink and a discharging source end at the same bottom edge."""
    regular = [n for n in names if not _is_leak(n) and not _is_storage_half(n)]
    leaks = [n for n in names if _is_leak(n)]
    storage = [n for n in names if _is_storage_half(n) and not _is_leak(n)]
    return regular + leaks + storage


def _spacer(column: int, index: int) -> dict[str, Any]:
    return {
        "name": f"{_SPACER_PREFIX}{column}.{index}",
        "depth": column,
        "value": 0,
        "label": {"show": False},
        "itemStyle": {"opacity": 0},
        "tooltip": {"show": False},
        "emphasis": {"disabled": True},
    }


def _column_items(column: int, names: list[str], spacers: int) -> list[dict[str, Any]]:
    """The column's nodes with `spacers` invisible zero-value nodes between
    them, as evenly as the gaps allow (extras from the top); a lone node
    gets them split above and below, so it is centred."""
    items: list[dict[str, Any]] = [{"name": n, "depth": column} for n in names]
    if spacers <= 0:
        return items
    counter = itertools.count()
    if len(items) == 1:
        above = [_spacer(column, next(counter)) for _ in range(spacers // 2)]
        below = [_spacer(column, next(counter)) for _ in range(spacers - spacers // 2)]
        return above + items + below
    gaps = len(items) - 1
    base, extra = divmod(spacers, gaps)
    out: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        out.append(item)
        if i < gaps:
            out.extend(
                _spacer(column, next(counter)) for _ in range(base + (i < extra))
            )
    return out


def sankey(data: SankeyData) -> dict[str, Any]:
    """Flows left to right, every column spanning the same height.

    A sankey is a DAG: a store drawn as one node with a link each way is a
    cycle, refused here with the cycle named, before ECharts throws on it.
    The template owns the layout ECharts would otherwise improvise: each
    node's column (`_depths`), the order within a column (`_column_order`:
    curtailment and losses below the regular nodes, a store's charging and
    discharging halves at the very bottom of their columns) and the vertical
    justification. ECharts gives every column the same gap between nodes, so
    a column with fewer nodes would be shorter by the missing gaps and drift;
    invisible zero-value spacer nodes make up the difference, which also
    switches ECharts to its zero-iteration layout that keeps the data order.
    A column still ends short when its values genuinely sum to less.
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
    depth = _depths(nodes, data.links)
    columns: dict[int, list[str]] = {}
    for node in nodes:
        columns.setdefault(depth[node], []).append(node)
    widest = max(len(names) for names in columns.values())
    items: list[dict[str, Any]] = []
    for column in sorted(columns):
        names = _column_order(columns[column])
        items.extend(_column_items(column, names, widest - len(names)))
    sinks = [n for n in nodes if n not in edges]
    right_margin = min(180, max(60, 12 + 7 * max((len(n) for n in sinks), default=0)))
    height = _height(300 + 12 * max(0, len(nodes) - 10))
    for item in items:
        if item["name"] in _thin_nodes(data.links, columns, widest, height):
            item["label"] = {"show": False}
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}: {c} " + data.unit},
        "series": [
            {
                "type": "sankey",
                "name": "flows",
                "left": 8,
                "right": right_margin,
                "top": _SANKEY_MARGIN,
                "bottom": _SANKEY_MARGIN,
                "nodeAlign": "justify",
                "nodeWidth": 14,
                "nodeGap": _SANKEY_NODE_GAP,
                "layoutIterations": 0,
                "draggable": False,
                "data": items,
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
    return _finish(option, {}, height=height)


_SANKEY_MARGIN = 12
_SANKEY_NODE_GAP = 10
# Under this a node's label is dropped: with `_SANKEY_NODE_GAP` between
# nodes, every label of a node this tall still has a line of its own.
_SANKEY_LABEL_MIN_PX = 3


def _thin_nodes(
    links: list[SankeyLink], columns: dict[int, list[str]], widest: int, height: int
) -> set[str]:
    """The nodes too thin to carry a label: ECharts scales every column to
    the tallest one's total over the height left after the gaps between
    `widest` nodes, so a node under `_SANKEY_LABEL_MIN_PX` on that scale
    keeps its name for the tooltip only, and a dense chart's thin flows
    stop stacking labels over each other."""
    inflow: dict[str, float] = {}
    outflow: dict[str, float] = {}
    for link in links:
        outflow[link.source] = outflow.get(link.source, 0.0) + link.value
        inflow[link.target] = inflow.get(link.target, 0.0) + link.value
    size = {
        name: max(inflow.get(name, 0.0), outflow.get(name, 0.0))
        for names in columns.values()
        for name in names
    }
    totals = [sum(size[n] for n in names) for names in columns.values()]
    tallest = max(totals, default=0.0)
    if tallest <= 0:
        return set()
    room = height - 2 * _SANKEY_MARGIN - (widest - 1) * _SANKEY_NODE_GAP
    px_per_unit = max(room, 1) / tallest
    return {n for n, v in size.items() if v * px_per_unit < _SANKEY_LABEL_MIN_PX}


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
            "top": 8,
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
_GRAPH_BOTTOM = 8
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
            {**_LEGEND_TOP, "data": order},
            {**_LEGEND, "selectedMode": False, "data": kind_entries},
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


# ── cost treemap ──────────────────────────────────────────────────────────


# The invisible root: no header band of its own, and gaps between its
# children that show the page rather than a border colour.
_TREEMAP_ROOT_LEVEL: dict[str, Any] = {"upperLabel": {"show": False}}
_TREEMAP_ROOT_STYLE: dict[str, Any] = {"borderWidth": 0, "borderColor": "transparent"}


def _treemap_sectors(items: list[CostItem]) -> list[str]:
    """Sector order: first appearance, then `other` for items without one."""
    order = list(dict.fromkeys(i.sector for i in items if i.sector))
    if any(i.sector is None for i in items):
        order.append(_GRAPH_OTHER_SECTOR)
    return order


def _treemap_panel(
    items: list[CostItem],
    colour: dict[str, str],
    *,
    by_sector: bool,
    name: str,
    top: int,
    height: int,
) -> dict[str, Any]:
    """One treemap series over `items`, the sectors known to `colour`.

    Nested when the items span more than one sector, flat otherwise; a flat
    panel ignores `by_sector` (one sector has nothing to distinguish).
    """
    order = _treemap_sectors(items)
    nested = len(order) > 1
    by_sector = by_sector and nested

    def leaf(item: CostItem, sector: str) -> dict[str, Any]:
        node: dict[str, Any] = {"name": item.name, "value": abs(item.value)}
        if by_sector:
            node["itemStyle"] = {"color": colour[sector]}
        return node

    if nested:
        tree: list[dict[str, Any]] = [
            {
                "name": sector,
                "itemStyle": {
                    "color": colour[sector] if by_sector else _NEUTRAL,
                    "borderColor": colour[sector] if by_sector else _NEUTRAL,
                },
                "children": [
                    leaf(i, sector)
                    for i in items
                    if (i.sector or _GRAPH_OTHER_SECTOR) == sector
                ],
            }
            for sector in order
        ]
        # Gaps show the parent's fill: the sector header colour between
        # carriers, the background between sectors. Leaves sharing their
        # sector's colour get a hairline border instead.
        leaf_style: dict[str, Any] = {"gapWidth": 1, "borderWidth": 0}
        if by_sector:
            leaf_style = {"gapWidth": 1, "borderWidth": 1, "borderColor": "#ffffff"}
        levels: list[dict[str, Any]] = [
            {
                **_TREEMAP_ROOT_LEVEL,
                "itemStyle": {**_TREEMAP_ROOT_STYLE, "gapWidth": 3},
            },
            {"itemStyle": {"gapWidth": 1, "borderWidth": 0}},
            {"itemStyle": leaf_style},
        ]
    else:
        tree = [leaf(i, order[0]) for i in items]
        levels = [
            {
                **_TREEMAP_ROOT_LEVEL,
                "itemStyle": {**_TREEMAP_ROOT_STYLE, "gapWidth": 2},
            },
            {"itemStyle": {"gapWidth": 1, "borderWidth": 0}},
        ]
    # Label colours are pinned: ECharts 6 label defaults follow theme tokens
    # and flip in the dark theme, while every fill here is a mid-tone.
    return {
        "type": "treemap",
        # The breadcrumb's root crumb is the series name.
        "name": name,
        "colorBy": "data",
        "left": 0,
        "right": 0,
        "top": top + _TREEMAP_BREADCRUMB + 8,
        "height": height - _TREEMAP_BREADCRUMB - 8,
        "roam": False,
        "nodeClick": "zoomToNode",
        "breadcrumb": {
            "show": True,
            "left": 0,
            "top": top,
            "height": _TREEMAP_BREADCRUMB,
        },
        "visibleMin": _TREEMAP_VISIBLE_MIN,
        "label": {
            "show": True,
            "fontSize": 11,
            "color": "#ffffff",
            "overflow": "truncate",
            "padding": 4,
        },
        "upperLabel": {
            "show": nested,
            "height": _TREEMAP_HEADER,
            "fontSize": 11,
            "fontWeight": "bold",
            "color": "#ffffff",
            "overflow": "truncate",
        },
        "levels": levels,
        "data": tree,
    }


def cost_treemap(data: CostTreemapData) -> dict[str, Any]:
    """One scenario's cost as a treemap: sectors outside, carriers inside.

    A negative component is a revenue, and a treemap has no room for it
    beside the costs (ECharts would clamp it to zero unseen), so the
    revenues get a second treemap of their own below the first, each
    panel titled and sized on its own scale: a small revenue still reads.
    A zero component is dropped. One sector, or none, draws a panel flat.
    `colour_by="carrier"` leaves the leaves uncoloured for the client and
    fills the sector headers neutral, which the client skips;
    `colour_by="sector"` writes the sector colour on header and leaves
    alike, so the client leaves the whole tree alone; the sector palette is
    assigned over both panels, so a sector keeps its colour across them.
    ECharts paints a parent's visible area, its header band and the gaps
    between its children, with the node's `borderColor`, not its `color`,
    so a sector carries the header colour as both. ECharts lays the cells
    out by size (its default sort); the sector order decides the palette
    and the data listing, not the position. `levels[k]` styles the nodes at
    depth k (0 the invisible root, whose own header band is switched off
    and whose gaps show the page; 1 sectors; 2 carriers); a level's colour
    ranges would map onto its children, so none are set.
    """
    items = [i for i in data.items if i.value != 0]
    if not items:
        msg = "every component is zero; nothing to draw"
        raise FigureTemplateError(msg)
    seen: set[str] = set()
    for item in items:
        if item.name in seen:
            msg = f"component {item.name!r} is listed twice"
            raise FigureTemplateError(msg)
        seen.add(item.name)
    order = _treemap_sectors(items)
    palette = [c for c in SCENARIO_PALETTE if c != _GRAPH_OTHER_COLOR]
    colour = {
        sector: _GRAPH_OTHER_COLOR
        if sector == _GRAPH_OTHER_SECTOR
        else palette[i % len(palette)]
        for i, sector in enumerate(order)
    }
    by_sector = data.colour_by == "sector"
    costs = [i for i in items if i.value > 0]
    revenues = [i for i in items if i.value < 0]
    root = data.scenario or _TREEMAP_ROOT

    if not revenues:
        height = _height(340 + 3 * len(costs))
        series = [
            _treemap_panel(
                costs, colour, by_sector=by_sector, name=root, top=0, height=height
            )
        ]
        option: dict[str, Any] = {
            "tooltip": {"trigger": "item", "formatter": "{b}: {c} " + data.unit},
            "series": series,
        }
        return _finish(option, {}, height=height)

    # Two panels, each titled, the revenue one on its own scale. The wanted
    # heights are scaled down together when the card would exceed the cap.
    panels = [
        (_TREEMAP_COST_TITLE, costs, 340 + 3 * len(costs)),
        (_TREEMAP_REVENUE_TITLE, revenues, 200 + 3 * len(revenues)),
    ]
    panels = [p for p in panels if p[1]]
    wanted = sum(h for _, _, h in panels) + len(panels) * _TREEMAP_TITLE
    wanted += (len(panels) - 1) * _TREEMAP_PANEL_GAP
    height = _height(wanted)
    scale = height / wanted
    titles: list[dict[str, Any]] = []
    series = []
    top = 0
    for index, (title, panel_items, panel_height) in enumerate(panels):
        titles.append(
            {
                # Kept by the client's layout step, unlike an agent's title.
                "id": f"panel-{index}",
                "text": f"{title} · {data.scenario}" if data.scenario else title,
                "left": 0,
                "top": top,
                "textStyle": _PANEL_TITLE_STYLE,
            }
        )
        top += _TREEMAP_TITLE
        scaled = round(panel_height * scale)
        series.append(
            _treemap_panel(
                panel_items,
                colour,
                by_sector=by_sector,
                name=title,
                top=top,
                height=scaled,
            )
        )
        top += scaled + _TREEMAP_PANEL_GAP
    option = {
        "title": titles,
        # {a} is the panel: a revenue hover says so next to its magnitude.
        "tooltip": {"trigger": "item", "formatter": "{a} · {b}: {c} " + data.unit},
        "series": series,
    }
    return _finish(option, {}, height=height)


# ── line charts ───────────────────────────────────────────────────────────
#
# Emission pathways, duration curves and time series share one look: crisp
# lines of width 2 without symbols, a cross axis pointer, series in scenario
# order from the palette. Their series are regions, buses, scenarios or
# pathways, never carriers, so the template writes the colour itself, into
# both the item and the line style (the client leaves a series alone once
# either is set; with only the item style set, ECharts would draw the line
# in its own palette).


def _line_style(
    index: int,
    count: int,
    *,
    width: float = 2,
    dash: str = "solid",
    colour: str | None = None,
) -> dict[str, Any]:
    colour = colour or SCENARIO_PALETTE[index % len(SCENARIO_PALETTE)]
    line: dict[str, Any] = {"color": colour, "width": width}
    if count > len(SCENARIO_PALETTE):
        # The palette has to cycle: thinner and a little translucent, so the
        # crowd reads as a bundle and the hovered series stands out.
        line = {"color": colour, "width": 1.2, "opacity": 0.85}
    if dash != "solid":
        line["type"] = dash
    return {"itemStyle": {"color": colour}, "lineStyle": line}


def _line(name: str, dataset: str, x: str, style: dict[str, Any]) -> dict[str, Any]:
    """A dataset-bound line in the given `_line_style`."""
    return {
        "type": "line",
        "name": name,
        "showSymbol": False,
        "emphasis": {"focus": "series"},
        **style,
        "datasetId": dataset,
        "encode": {"x": x, "y": name},
    }


def _zero_line() -> dict[str, Any]:
    """A dotted line at zero, for a chart whose values dip below it."""
    return {
        "silent": True,
        "symbol": "none",
        "lineStyle": {"type": "dotted", "color": _NEUTRAL, "width": 1},
        "label": {"show": False},
        "data": [{"yAxis": 0}],
    }


def _has_negative(series: list[NamedSeries]) -> bool:
    return any(v is not None and v < 0 for s in series for v in s.data)


def _check_pathway(pathway: Pathway, what: str) -> None:
    if len(pathway.data) != len(pathway.years):
        msg = f"{what} has {len(pathway.data)} values for {len(pathway.years)} years"
        raise FigureTemplateError(msg)
    if any(b <= a for a, b in itertools.pairwise(pathway.years)):
        msg = f"{what} years must increase: {pathway.years}"
        raise FigureTemplateError(msg)


def emission_pathways(data: EmissionPathwaysData) -> dict[str, Any]:
    """A region's emissions: the data to date on the left, projections on the right.

    The history is one grey line ending in a dot labelled with the last data
    year and value, the region's first-year level a dotted reference line.
    From that dot every projection leaves as a dashed line named at its end,
    over a shaded band labelled "Projections", so the reader never mistakes
    a projection for data. No legend: the end labels are the legend.
    """
    history = data.history
    _check_pathway(history, "history")
    if len(history.years) < _MIN_POINTS:
        msg = "history needs at least two years"
        raise FigureTemplateError(msg)
    today, level = history.years[-1], history.data[-1]
    names: list[str] = []
    for pathway in data.projections:
        _check_pathway(pathway, f"projection {pathway.name!r}")
        if pathway.years[0] <= today:
            msg = (
                f"projection {pathway.name!r} starts in {pathway.years[0]}, not "
                f"after the last history year {today}"
            )
            raise FigureTemplateError(msg)
        if pathway.name in names or pathway.name == "History":
            msg = f"projection {pathway.name!r} is named twice"
            raise FigureTemplateError(msg)
        names.append(pathway.name)
    first = history.years[0]
    last = max([today, *(p.years[-1] for p in data.projections)])
    columns = ["year", "History", *names]
    # One row per calendar year of the span on a category axis (a value axis
    # would print "1,990"); a series' line runs straight across a year it
    # has no value for (`connectNulls`), which is what a pathway between
    # two of its own points means.
    cells: dict[int, list[float | None]] = {
        year: [None] * (len(columns) - 1) for year in range(first, last + 1)
    }
    for year, value in zip(history.years, history.data, strict=True):
        cells[year][0] = value
    for index, pathway in enumerate(data.projections, start=1):
        cells[today][index] = level
        for year, value in zip(pathway.years, pathway.data, strict=True):
            cells[year][index] = value
    rows: list[list[Any]] = [[str(year), *cells[year]] for year in sorted(cells)]
    # The today label goes where neither the history nor the projections
    # run: above the dot when the history falls into it, below when it rises.
    pairs = zip(history.years, history.data, strict=True)
    decade = next((v for y, v in pairs if y >= today - _LABEL_TREND_YEARS), level)
    label_position = "bottom" if level > decade else "top"

    series: list[dict[str, Any]] = [
        {
            "type": "line",
            "name": "History",
            "showSymbol": False,
            "connectNulls": True,
            "itemStyle": {"color": _NEUTRAL},
            "lineStyle": {"color": _NEUTRAL, "width": 2.5},
            "emphasis": {"focus": "series"},
            "datasetId": "pathways",
            "encode": {"x": "year", "y": "History"},
            "markPoint": {
                "symbol": "circle",
                "symbolSize": 10,
                "itemStyle": {"color": _NEUTRAL},
                "label": {"show": True, "position": label_position, "distance": 8},
                "data": [
                    {
                        "coord": [str(today), level],
                        "value": f"{today}: {level:g} {data.unit}",
                    }
                ],
            },
            "markLine": {
                "silent": True,
                "symbol": "none",
                "lineStyle": {"type": "dotted", "color": _NEUTRAL, "width": 1},
                "label": {
                    "position": "insideMiddleTop",
                    "formatter": f"{first} level",
                    "color": _NEUTRAL,
                },
                "data": [{"yAxis": history.data[0]}],
            },
            "markArea": {
                "silent": True,
                "label": {
                    "show": True,
                    "position": "insideTop",
                    "color": _NEUTRAL,
                    "fontSize": 12,
                },
                "data": [
                    [
                        {
                            "name": "Historical data",
                            "xAxis": str(first),
                            "itemStyle": {"color": _NEUTRAL, "opacity": 0},
                        },
                        {"xAxis": str(today)},
                    ],
                    [
                        {
                            "name": "Projections",
                            "xAxis": str(today),
                            "itemStyle": {"color": _NEUTRAL, "opacity": 0.08},
                        },
                        {"xAxis": str(last)},
                    ],
                ],
            },
        }
    ]
    for index, pathway in enumerate(data.projections):
        colour = SCENARIO_PALETTE[index % len(SCENARIO_PALETTE)]
        series.append(
            {
                "type": "line",
                "name": pathway.name,
                "showSymbol": False,
                "connectNulls": True,
                "itemStyle": {"color": colour},
                "lineStyle": {"color": colour, "width": 2, "type": "dashed"},
                "emphasis": {"focus": "series"},
                "endLabel": {
                    "show": True,
                    "formatter": "{a}",
                    "distance": 6,
                    "width": 120,
                    "overflow": "break",
                    "color": colour,
                },
                "labelLayout": {"moveOverlap": "shiftY"},
                "datasetId": "pathways",
                "encode": {"x": "year", "y": pathway.name},
            }
        )
    step = 10 if last - first >= _DECADE_TICKS_ABOVE else 5
    option: dict[str, Any] = {
        "dataset": [{"id": "pathways"}],
        "tooltip": _LINE_TOOLTIP,
        "grid": {
            "left": _AXIS_NAME_MARGIN,
            "right": 130 if data.projections else 24,
            "top": 40 if data.region else 28,
            "bottom": 8,
            "containLabel": True,
        },
        "xAxis": {
            "type": "category",
            "boundaryGap": False,
            "axisLabel": {"interval": step - 1},
            "axisTick": {"interval": step - 1, "alignWithLabel": True},
            "splitLine": {"show": False},
        },
        "yAxis": {**_value_axis(data.unit), "min": 0},
        "series": series,
    }
    if data.region:
        option["title"] = {
            "text": data.region,
            "left": 0,
            "top": 0,
            "textStyle": _PANEL_TITLE_STYLE,
        }
    return _finish(option, {"pathways": _dataset(columns, rows)}, height=360)


def _resample_sorted(values: list[float], points: int) -> list[float]:
    """The descending curve of `values` at `points` evenly spaced quantiles,
    the extremes included, by linear interpolation between neighbours."""
    ordered = sorted(values, reverse=True)
    n = len(ordered)
    if n <= points:
        return ordered
    out: list[float] = []
    for i in range(points):
        pos = i * (n - 1) / (points - 1)
        low = int(pos)
        frac = pos - low
        high = min(low + 1, n - 1)
        out.append(round(ordered[low] + (ordered[high] - ordered[low]) * frac, 4))
    return out


def duration_curves(data: DurationCurvesData) -> dict[str, Any]:
    """Sorted curves over the share of hours, one line per bus or scenario.

    Each series is sorted descending and resampled to one shared grid of
    quantile points over 0-100 % of its hours, so an hourly and a
    three-hourly year sit on the same axis and a year of prices costs the
    figure a few hundred rows.
    """
    curves: list[tuple[str, list[float]]] = []
    for entry in data.series:
        values = [v for v in entry.data if v is not None]
        if len(values) < _MIN_POINTS:
            msg = f"series {entry.name!r} needs at least two values"
            raise FigureTemplateError(msg)
        curves.append((entry.name, values))
    points = min(_CURVE_POINTS, max(len(v) for _, v in curves))
    sampled = [(name, _resample_sorted(values, points)) for name, values in curves]
    # One row per share on the grid. A series shorter than the grid keeps
    # its own points at its own shares and runs straight between them
    # (`connectNulls`), the rest share every row.
    columns = ["share", *(name for name, _ in sampled)]
    cells: dict[float, list[float | None]] = {}
    for column, (_, values) in enumerate(sampled):
        n = len(values)
        for i, value in enumerate(values):
            share = round(100 * i / (n - 1), 3)
            cells.setdefault(share, [None] * len(sampled))[column] = value
    rows: list[list[Any]] = [[share, *cells[share]] for share in sorted(cells)]
    count = len(sampled)
    colours = _series_colours(data.series)
    series = [
        {
            **_line(
                name,
                "curves",
                "share",
                _line_style(i, count, colour=colours.get(name)),
            ),
            "connectNulls": True,
        }
        for i, (name, _) in enumerate(sampled)
    ]
    if _has_negative(data.series):
        series[0]["markLine"] = _zero_line()
    grid = {**_GRID, "left": _AXIS_NAME_MARGIN}
    option: dict[str, Any] = {
        "dataset": [{"id": "curves"}],
        "tooltip": _LINE_TOOLTIP,
        "grid": grid,
        "xAxis": {
            "type": "value",
            "min": 0,
            "max": 100,
            "name": "Share of hours (%)",
            "nameLocation": "middle",
            "nameGap": 26,
            "axisLine": {"onZero": False},
            "splitLine": {"show": False},
        },
        "yAxis": _value_axis(data.unit),
        "series": series,
    }
    if count > 1:
        option["legend"] = {**_LEGEND, "data": [name for name, _ in sampled]}
    option["grid"]["bottom"] = 24
    return _finish(option, {"curves": _dataset(columns, rows)}, height=360)


def _time_series_rows(
    data: TimeSeriesData, names: list[str]
) -> tuple[list[str], list[list[Any]]]:
    """One row per snapshot: every series, then each band's floor and range."""
    columns = ["snapshot", *names]
    band_names = [name for name in names if name in data.bands]
    for name in band_names:
        columns += [f"{name} low", f"{name} range"]
    rows: list[list[Any]] = []
    for i, snapshot in enumerate(data.snapshots):
        row: list[Any] = [snapshot, *(entry.data[i] for entry in data.series)]
        for name in band_names:
            low, high = data.bands[name].low[i], data.bands[name].high[i]
            row += [low, None if low is None or high is None else high - low]
        rows.append(row)
    return columns, rows


def _band_series(name: str, colour: str) -> list[dict[str, Any]]:
    """The two silent stacked lines of one band: an invisible floor at the
    low value and a translucent area of the series' colour on top of it."""
    silent: dict[str, Any] = {
        "type": "line",
        "stack": f"band {name}",
        "silent": True,
        "showSymbol": False,
        "tooltip": {"show": False},
        "lineStyle": {"opacity": 0},
        "itemStyle": {"color": colour},
        "datasetId": "series",
    }
    return [
        {
            **silent,
            "name": f"\u200b{name} low",
            "encode": {"x": "snapshot", "y": f"{name} low"},
        },
        {
            **silent,
            "name": f"\u200b{name} range",
            "areaStyle": {"color": colour, "opacity": 0.15},
            "encode": {"x": "snapshot", "y": f"{name} range"},
        },
    ]


# The most lines one chart carries: a reader follows six, never thirty.
_MAX_LINES = 6
# Line styles telling variants (networks, scenarios) apart, in variant order.
_LINE_TYPES: tuple[str, ...] = ("solid", "dashed", "dotted")
_LINE_WIDTH = 3
# Below this many points a "time series" is a handful of values.
_FEW_POINTS = 30
# Unit ladders the template climbs while the largest value is 1000 or more.
_UNIT_LADDERS: tuple[tuple[str, ...], ...] = (
    ("kW", "MW", "GW", "TW"),
    ("kWh", "MWh", "GWh", "TWh"),
)
_SCALE_AT = 1000.0

TIME_SERIES_GUIDANCE = """\
Line chart guidance. At most six lines: a reader follows six, never thirty.
When the question names no particular use, bundle the carriers into the few
uses that matter (power, heat and buildings, industry, transport, and the
fuel's own storage and transport) by summing them, and leave the
transport-only rows (pipelines, stores) out of a consumption chart or name
them as such. Compare networks in one chart only when the comparison is the
question, and then as `variant` on each series (the line style: solid,
dashed, dotted), never as a name prefix or a colour of its own; colour is
the quantity. When the comparison is not the point, or one network's
composition is the story, draw `energy_balance` stacked areas for that
network instead. Power reads in GW past 1,000 MW and energy in GWh or TWh
(the template scales both); prices stay in EUR/MWh or $/MWh. A series flat
over the whole period is a number for the text, not a line.
"""


def _series_label(entry: NamedSeries, *, variants: bool) -> str:
    """What the legend and the dataset column call a series."""
    if variants and entry.variant:
        return f"{entry.name} — {entry.variant}"
    return entry.name


def _scale_unit(data: TimeSeriesData) -> tuple[TimeSeriesData, str | None]:
    """Climb a power or energy unit ladder while the largest value is 1000+.

    Prices and units off the ladders are left alone. Bands scale with their
    series. Returns the data as drawn and the note saying what changed.
    """
    ladder = next((rungs for rungs in _UNIT_LADDERS if data.unit in rungs), None)
    if ladder is None:
        return data, None
    values = [abs(v) for s in data.series for v in s.data if v is not None]
    values += [
        abs(v)
        for band in data.bands.values()
        for v in [*band.low, *band.high]
        if v is not None
    ]
    largest = max(values, default=0.0)
    rung = ladder.index(data.unit)
    factor = 1.0
    while largest / factor >= _SCALE_AT and rung + 1 < len(ladder):
        factor *= _SCALE_AT
        rung += 1
    if factor == 1.0:
        return data, None

    def scaled(values: list[float | None]) -> list[float | None]:
        return [None if v is None else round(v / factor, 3) for v in values]

    series = [s.model_copy(update={"data": scaled(s.data)}) for s in data.series]
    bands = {
        name: Band(low=scaled(band.low), high=scaled(band.high))
        for name, band in data.bands.items()
    }
    unit = ladder[rung]
    return (
        data.model_copy(update={"series": series, "bands": bands, "unit": unit}),
        f"values scaled from {data.unit} to {unit}",
    )


def _flat_series(data: TimeSeriesData, labels: list[str]) -> list[str]:
    """The labels of series holding one value over the whole period."""
    return [
        label
        for label, entry in zip(labels, data.series, strict=True)
        if len({v for v in entry.data if v is not None}) <= 1
    ]


def _time_series_labels(data: TimeSeriesData) -> tuple[list[str], list[str]]:
    """The series' labels and the variants in order, refusing what one line
    chart cannot carry: too many snapshots, lines or variants, a mismatched
    length, a duplicate label, a band naming no series."""
    count = len(data.snapshots)
    if count > _MAX_SNAPSHOTS:
        msg = (
            f"{count} snapshots is over the {_MAX_SNAPSHOTS} the chart can carry; "
            "resample to daily means, or take a representative period, first"
        )
        raise FigureTemplateError(msg)
    if len(data.series) > _MAX_LINES:
        msg = (
            f"{len(data.series)} lines is over the {_MAX_LINES} one chart carries; "
            "sum the series into the few uses or carriers the question is about, "
            "chart one network, or draw energy_balance stacked areas instead"
        )
        raise FigureTemplateError(msg)
    _check_lengths(data.series, count, "snapshots")
    variants = [entry.variant for entry in data.series if entry.variant]
    variant_order = list(dict.fromkeys(variants))
    if len(variant_order) > len(_LINE_TYPES):
        msg = (
            f"{len(variant_order)} variants is over the {len(_LINE_TYPES)} line "
            "styles tell apart; compare at most three networks in one line chart"
        )
        raise FigureTemplateError(msg)
    has_variants = bool(variant_order)
    labels = [_series_label(e, variants=has_variants) for e in data.series]
    if len(set(labels)) != len(labels):
        msg = "series names must be unique (per variant when variants are given)"
        raise FigureTemplateError(msg)
    for name, band in data.bands.items():
        if name not in labels:
            msg = f"band {name!r} names no series"
            raise FigureTemplateError(msg)
        if len(band.low) != count or len(band.high) != count:
            msg = f"band {name!r} does not match the {count} snapshots"
            raise FigureTemplateError(msg)
    return labels, variant_order


def _time_series_notes(
    data: TimeSeriesData, labels: list[str], scale_note: str | None
) -> list[str]:
    """What the caller should know about the chart as drawn."""
    notes: list[str] = []
    if scale_note:
        notes.append(scale_note)
    if flat := _flat_series(data, labels):
        notes.append(
            "flat over the whole period, a number for the text rather than a "
            f"line: {', '.join(flat)}"
        )
    if (count := len(data.snapshots)) < _FEW_POINTS:
        notes.append(
            f"{count} points only; a time series usually reads better at daily "
            "or finer resolution"
        )
    return notes


def time_series(data: TimeSeriesData) -> Drawn:
    """One line per quantity over time, a shaded range where given.

    At most six lines. Colour is the quantity (the series name), chosen per
    series or taken from the palette; a series' `variant` (the network or
    scenario in a comparison) is its line style, so the same quantity in two
    networks shares a colour and differs in dash.
    Power and energy climb their unit ladder (MW to GW) once values pass a
    thousand. A band (the daily minimum and maximum around a daily mean, say)
    is two silent stacked lines: an invisible floor and a translucent area of
    the series' colour on top of it; its key is the series' label. Zoom by
    wheel always; past a thousand snapshots the slider appears as well.
    """
    labels, variant_order = _time_series_labels(data)
    data, scale_note = _scale_unit(data)
    notes = _time_series_notes(data, labels, scale_note)
    count = len(data.snapshots)
    columns, rows = _time_series_rows(data, labels)
    colour_order = list(dict.fromkeys(entry.name for entry in data.series))
    chosen = _series_colours(data.series)
    n = len(labels)
    series: list[dict[str, Any]] = []
    for label, entry in zip(labels, data.series, strict=True):
        index = colour_order.index(entry.name)
        dash = "solid"
        if entry.variant:
            dash = _LINE_TYPES[variant_order.index(entry.variant)]
        style = _line_style(
            index, n, width=_LINE_WIDTH, dash=dash, colour=chosen.get(entry.name)
        )
        line = _line(label, "series", "snapshot", style)
        series.append(line)
        if label in data.bands:
            series += _band_series(label, line["lineStyle"]["color"])
    if _has_negative(data.series):
        series[0]["markLine"] = _zero_line()
    slider = count > _SLIDER_ABOVE
    slider_bottom = 12
    slider_height = 22
    grid = {**_GRID, "left": _AXIS_NAME_MARGIN}
    if slider:
        grid["bottom"] = slider_bottom + slider_height + 30
    option: dict[str, Any] = {
        "dataset": [{"id": "series"}],
        "tooltip": _LINE_TOOLTIP,
        "grid": grid,
        "xAxis": {**_time_axis(), "axisLine": {"onZero": False}},
        "yAxis": _value_axis(data.unit),
        "dataZoom": [{"type": "inside"}],
        "series": series,
    }
    if slider:
        option["dataZoom"].append(
            {
                "type": "slider",
                "bottom": slider_bottom,
                "height": slider_height,
                "brushSelect": False,
            }
        )
    if n > 1:
        legend = {**_LEGEND, "data": labels}
        if variant_order:
            # The default line icon draws each series' own dash, which is
            # what tells the variants apart; a square swatch would not. Wide
            # enough for a dash pattern, the symbol dot hidden.
            legend.pop("icon")
            legend.update(
                {
                    "itemWidth": 28,
                    "itemHeight": 10,
                    "lineStyle": {"width": _LINE_WIDTH},
                    "itemStyle": {"opacity": 0},
                }
            )
        option["legend"] = legend
    figure = _finish(option, {"series": _dataset(columns, rows)}, height=360)
    return Drawn(figure, notes)


# ── assumptions ───────────────────────────────────────────────────────────

# The quantities the assumptions chart draws: dataset column, panel title,
# its value axis unit, the prepared table's value column and the `has_<attr>`
# column that says whether the raw data provided it (a fill value draws
# nothing). Investment is split by its unit so per-kW and per-kWh never
# share an axis; a capex in neither unit (DAC's per tCO2/h) is not charted.
_ASSUMPTION_PANELS: tuple[tuple[str, str, str, str, str], ...] = (
    ("capex_eur_per_kw", "Investment", "EUR/kW", "investment", "has_investment"),
    ("capex_eur_per_kwh", "Storage energy", "EUR/kWh", "investment", "has_investment"),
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
        **_LEGEND_TOP,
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
# What a tick on the efficiency panel reads as when it is not a plain
# efficiency, shown under the tick and as the hover's unit.
_KIND_TICK: dict[str, str] = {"cop": "COP", "round_trip": "round trip"}
_CF_TICK = "capacity factor"
# A storage's bar on the per-kW panel is its charger and discharger's cost.
_LINK_TICK = "EUR/kW power"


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
    # Storages whose per-kW investment is their charger and discharger's.
    linked: set[str] = field(default_factory=set)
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
    *, x_index: int, y_index: int, tech: str, cf: CapacityFactor
) -> list[dict[str, Any]]:
    """A capacity factor as a line from the lowest to the highest region
    with a dash at the mean; the tick says it is a capacity factor."""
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
            "label": _point_label(show=labels, tag=None),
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
    *, x_index: int, y_index: int, panel: _Panel, ctx: _Context
) -> list[dict[str, Any]]:
    """The efficiency panel: ranges for capacity factors, tagged points for
    given efficiencies, plain points per horizon from the cost table."""
    series: list[dict[str, Any]] = []
    plain: list[str] = []
    for tech in panel.techs:
        if (cf := ctx.capacity_factors.get(tech)) is not None:
            series.extend(
                _range_series(x_index=x_index, y_index=y_index, tech=tech, cf=cf)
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
    """What the efficiency panel's marks mean, only the parts it shows; the
    unit is the axis name's and a tick names its own quantity."""
    parts = []
    if any(t in ctx.capacity_factors for t in panel.techs):
        parts.append("range: lowest to highest region, dash at the mean")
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


def _tick_unit(panel: _Panel, tech: str, ctx: _Context) -> str | None:
    """The quantity a tick reads in when it is not its panel's axis unit:
    a capacity factor, a COP or a round trip on the efficiency panel, a
    storage's power-side cost on the per-kW one."""
    if panel.key == _CF_KEY:
        if tech in ctx.capacity_factors:
            return _CF_TICK
        eff = ctx.efficiencies.get(tech)
        return None if eff is None else _KIND_TICK.get(eff.kind)
    if panel.key == _POWER_KEY and tech in ctx.linked:
        return _LINK_TICK
    return None


def _label_metrics(panel: _Panel, slot_px: float, ctx: _Context) -> tuple[int, int]:
    """The category labels' font size and line count for a slot width.

    Display names are the client's, so the ids stand in for them (with two
    characters of slack): the font shrinks when the longest word would not
    fit the slot, and the line count says how much room the row needs,
    counting a tick's own unit (bracketed) on the lines under its name.
    """
    label_width = max(44, int(slot_px) - 8)
    longest_word = max((len(w) for t in panel.techs for w in t.split()), default=1)
    font = next(
        (f for f in (11, 10) if (longest_word + 2) * _CHAR_WIDTH[f] <= label_width),
        9,
    )
    per_line = max(1, int(label_width / _CHAR_WIDTH[font]))

    def depth(tech: str) -> int:
        lines = math.ceil((len(tech) + 2) / per_line)
        unit = _tick_unit(panel, tech, ctx)
        if unit:
            lines += math.ceil((len(unit) + 4) / per_line)
        return lines

    lines = max((depth(t) for t in panel.techs), default=1)
    return font, min(lines, 5)


def _row_extra_height(row: list[_Panel], widths: list[float], ctx: _Context) -> int:
    """Extra row height for category labels deeper than two lines."""
    deepest = 0
    for panel, width in zip(row, widths, strict=True):
        slot_px = width / 100 * _CANVAS_WIDTH / len(panel.techs)
        deepest = max(deepest, _label_metrics(panel, slot_px, ctx)[1])
    return max(0, deepest - _BASE_LABEL_LINES) * _LABEL_LINE_HEIGHT


def _category(panel: _Panel, tech: str, ctx: _Context) -> str | dict[str, Any]:
    """A panel's x-axis entry: the bare id, or with its consumers and unit."""
    entry: dict[str, Any] = {"value": tech}
    if panel.key == _FUEL_KEY and ctx.used_by.get(tech):
        entry["note"] = ctx.used_by[tech]
    if unit := _tick_unit(panel, tech, ctx):
        entry["unit"] = unit
    return entry if len(entry) > 1 else tech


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
    font, _lines = _label_metrics(panel, slot_px, ctx)
    blocks = _sector_blocks(panel.techs, ctx.sectors)
    grouped = len(blocks) > 1
    grid_index = len(layout.grids)
    x_index = len(layout.x_axes)
    y_index = len(layout.y_axes)
    is_cf = panel.key == _CF_KEY
    # A `panel` id tells the client's layout step this grid and its title
    # are a template's subplot: the grid keeps its labels inside its own
    # rect and the title stays, where an agent's would be dropped.
    panel_id = f"panel-{grid_index}"
    layout.grids.append(
        {
            "id": panel_id,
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
            # A category may name related ids, which the client shows under
            # the label in parentheses and in the hover header, and its own
            # unit, shown bracketed under it and as the hover's unit.
            "data": [_category(panel, t, ctx) for t in panel.techs],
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
            "name": panel.unit,
            "nameLocation": "middle",
            "nameGap": 34,
            "nameTextStyle": {"fontSize": 10, "color": "#6b7280"},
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
    subtext = _efficiency_subtext(panel, ctx) if is_cf else ""
    layout.titles.append(
        {
            "id": panel_id,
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
        linked=set(links),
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
        this_height = row_height + _row_extra_height(row_panels, widths, ctx)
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


# ── registry ──────────────────────────────────────────────────────────────

COLOUR_GUIDANCE = """\
Colour guidance. A series that is a model carrier carries the carrier's own
colour, the one the statistics profile's `colours` lists, so it matches
every other chart of the network. A series you named yourself (a use, a
sector, a region, a scenario) gets a `colour` you choose for its meaning,
following the field's conventions: heat and buildings warm (reds, oranges),
electricity and power blues, industry slate and dark greys, transport
greens, hydrogen turquoise, gas orange-brown, biomass olive, storage
purple; one kind of thing is one colour family. A comparison of networks is
never told apart by colour: that is the line style. Keep colours apart,
avoid pale yellows and near-white, and where the palette would paint the
rest (lines, grouped bars, duration curves) colour every series or none.
"""

# Per-kind judgement the model reads with every draw and refusal of that
# kind, and nowhere else: a line chart's gotchas arrive when a line chart is
# what is being drawn. Every kind that takes a chosen colour carries the
# colour guidance after its own. Kinds without an entry ship none yet.
SANKEY_GUIDANCE = (
    "Sankey guidance: a sankey follows one quantity from where it comes from to "
    "where it goes, left to right, so it has one bus in focus and shows what "
    "supplies that bus, what draws from it and one hop beyond each; the whole "
    "network at once is a wall a reader cannot follow. A store is two nodes, a "
    "charging sink and a discharging source, and a bus that is both fed and "
    "drawn from within the picture is two nodes too (from X, to X), since the "
    "flows form no cycle. For a carrier of a project network the app's "
    "energy_flows kind with bus_carrier draws exactly this; a hand-built "
    "sankey is for flows the network does not hold."
)

GUIDANCE: dict[str, str] = {
    "sankey": SANKEY_GUIDANCE,
    "time_series": TIME_SERIES_GUIDANCE + "\n" + COLOUR_GUIDANCE,
    "grouped_bars": BARS_GUIDANCE + "\n" + COLOUR_GUIDANCE,
    "stacked_bars": BARS_GUIDANCE + "\n" + COLOUR_GUIDANCE,
    "cost_breakdown": COLOUR_GUIDANCE,
    "duration_curves": COLOUR_GUIDANCE,
    "energy_balance": ENERGY_BALANCE_GUIDANCE + "\n" + COLOUR_GUIDANCE,
}

_MODELS: dict[str, type[BaseModel]] = {
    "grouped_bars": GroupedBarsData,
    "stacked_bars": StackedBarsData,
    "cost_breakdown": CostBreakdownData,
    "cost_treemap": CostTreemapData,
    "energy_balance": EnergyBalanceData,
    "sankey": SankeyData,
    "capacity_map": CapacityMapData,
    "conversion_graph": ConversionGraphData,
    "emission_pathways": EmissionPathwaysData,
    "duration_curves": DurationCurvesData,
    "time_series": TimeSeriesData,
}
_DRAWERS: dict[str, Callable[[Any], dict[str, Any] | Drawn]] = {
    "grouped_bars": grouped_bars,
    "stacked_bars": stacked_bars,
    "cost_breakdown": cost_breakdown,
    "cost_treemap": cost_treemap,
    "energy_balance": energy_balance,
    "sankey": sankey,
    "capacity_map": capacity_map,
    "conversion_graph": conversion_graph,
    "emission_pathways": emission_pathways,
    "duration_curves": duration_curves,
    "time_series": time_series,
}


def _validated(kind: str, data: dict[str, Any]) -> BaseModel:
    model = _MODELS.get(kind)
    if model is None:
        msg = f"unknown figure kind {kind!r}; one of {', '.join(KINDS)}"
        raise FigureTemplateError(msg)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        lines = [
            f"{'.'.join(str(p) for p in err['loc']) or 'data'}: {err['msg']}"
            for err in exc.errors()
        ]
        msg = f"{kind} data rejected:\n" + "\n".join(lines)
        raise FigureTemplateError(msg) from exc


def draw_with_notes(kind: str, data: dict[str, Any]) -> Drawn:
    """The figure of one template kind over a JSON payload, with its notes.

    A payload that does not fit the kind raises `FigureTemplateError` with
    pydantic's field-level messages, the shape a retrying model can act on.
    A kind with `GUIDANCE` appends it to every refusal, once, so the model
    reads the kind's judgement exactly when that kind is in play.
    """
    guidance = GUIDANCE.get(kind)
    try:
        payload = _validated(kind, data)
        result = _DRAWERS[kind](payload)
    except FigureTemplateError as exc:
        if guidance and guidance not in exc.detail:
            msg = f"{exc.detail}\n\n{guidance}"
            raise FigureTemplateError(msg) from exc
        raise
    return result if isinstance(result, Drawn) else Drawn(result)


def draw(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """The figure alone; `draw_with_notes` for what the builder did to the data."""
    return draw_with_notes(kind, data).figure
