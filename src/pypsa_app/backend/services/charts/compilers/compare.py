"""Scenario comparisons: bars per scenario, waterfalls, dot rows, scenario
lines, a scorecard and the panels that hold them.

Every compiler takes a tidy frame whose `network` column holds the record
paths in the order the definition gave them; the client turns each into the
scenario's display name and colour (`chart-style.ts`), so a rename never
serves a stale chart. A series the house style draws in a way of its own
carries a `role`:

- `total`: the scatter of each scenario's net total, an ink diamond (or, with
  nothing below zero, the total lettered over the bar alone);
- `base`: a waterfall's invisible footing, never coloured, listed or hovered;
- `step`: a waterfall's visible steps, each item with its signed `delta`;
- `scenario`: a dot or line per scenario;
- `range`: the rule from a row's lowest to its highest dot.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from pypsa_app.backend.schemas.charts import DEFAULT_HEIGHT, MIN_HEIGHT
from pypsa_app.backend.services.charts.compilers.axes import (
    BAR_MAX_WIDTH,
    BAR_TOOLTIP,
    LINE_TOOLTIP,
    STACK_TOOLTIP,
    Drawn,
    category_axis,
    clamp_height,
    grid,
    legend,
    value_axis,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key, number

if TYPE_CHECKING:
    from collections.abc import Sequence

NETWORK: Final = "network"
NET_TOTAL: Final = "net total"
NET_CHANGE: Final = "net change"
# Past this many scenarios the totals go unlettered: the diamonds still mark them.
LABELLED_TOTALS: Final = 10
# Rows of a dot plot, and the band a row takes.
DOT_ROW_PX: Final = 26
DOT_BASE_PX: Final = 90
DOT_SIZE: Final = 9
DIAMOND_SIZE: Final = 11
# Up to this many scenarios, a bar chart is drawn this much lower.
FEW_SCENARIOS: Final = 3
FEW_LOWER_PX: Final = 40
# The share of the value axis kept past the stacks for their lettered totals.
TOTALS_ROOM: Final = 0.06
# A stack whose net is under this share of its gross is a balance: no total.
BALANCED: Final = 1e-3
# A change in percent at which a scorecard cell takes its ramp's end colour.
CARD_SATURATES: Final = 20.0
# A scorecard row, and its header band.
CARD_ROW_PX: Final = 34
CARD_BASE_PX: Final = 70
# Panels: the title and unit band over each, the plot, its tick labels, its
# legend and the gap under it; the card width they share.
PANEL_TITLE_PX: Final = 24
PANEL_UNIT_PX: Final = 20
PANEL_PX: Final = 170
PANEL_TICKS_PX: Final = 40
PANEL_GAP_PX: Final = 16
PANEL_CARD_PX: Final = 880
PANEL_LABEL_PX: Final = 48
PANEL_TILTED_PX: Final = 96
_PANEL_PLOT_PX: Final = PANEL_TITLE_PX + PANEL_UNIT_PX + PANEL_PX + PANEL_TICKS_PX
PANELS_MAX_PX: Final = 1600
# A waterfall whose running totals all sit within this share of the lowest
# breaks its value axis, so steps of a few percent are not dwarfed by the
# totals; the gap the break takes, as a share of the axis.
BREAK_SHARE: Final = 0.25
BREAK_GAP: Final = "6%"
LEGEND_ROW_PX: Final = 20
LEGEND_SWATCH_PX: Final = 30
LEGEND_CHAR_PX: Final = 6.4
_RIGHT_PCT: Final = 3.0
_INSET_PX: Final = 8
# Headroom past the longest bar on a panel's value axis, so the value label the
# client prints outward of the bar stays inside the panel instead of running
# into the next one's category labels; a bar reads along, a column reads up.
_LABEL_ROOM_ALONG: Final = "25%"
_LABEL_ROOM_UP: Final = "12%"


@dataclass(frozen=True)
class Groups:
    """The groups a scenario's total splits into, in stacking order, and the
    `colorKey` dimension each is coloured by."""

    names: list[str]
    dimension: str
    colors: dict[str, dict[str, str]] = field(default_factory=dict)

    def key(self, name: str) -> dict[str, str]:
        """The `colorKey` of group `name`."""
        return self.colors.get(name) or color_key(self.dimension, name)


def _cell(table: dict[tuple[str, str], float], network: str, group: str) -> float:
    return table.get((network, group), 0.0)


def stacked(
    values: dict[tuple[str, str], float],
    networks: Sequence[str],
    groups: Groups,
    unit: str | None,
    *,
    total_name: str = NET_TOTAL,
    totals: bool = True,
    share: bool = False,
) -> Drawn:
    """One bar per scenario stacked by group, negatives below zero, and the
    net total of each as a diamond (lettered with up to `LABELLED_TOTALS`);
    `totals` off for a balance, whose net is its losses.

    `values` maps `(network, group)` to the amount; a missing pair is zero.
    """
    categories = list(networks)
    if groups.dimension == NETWORK:
        return _scenario_bars(values, categories, unit)
    series: list[dict[str, Any]] = []
    for name in groups.names:
        data = [number(_cell(values, n, name)) for n in categories]
        if all(not v for v in data):
            continue
        series.append(
            {
                "type": "bar",
                "name": name,
                "stack": "total",
                "stackStrategy": "samesign",
                "barMaxWidth": BAR_MAX_WIDTH,
                "emphasis": {"focus": "series"},
                "colorKey": groups.key(name),
                "data": [v if v else None for v in data],
            }
        )
    nets = [sum(_cell(values, n, g) for g in groups.names) for n in categories]
    below = any(_cell(values, n, g) < 0 for n in categories for g in groups.names)
    lettered = len(categories) <= LABELLED_TOTALS
    gross = max(
        (sum(abs(_cell(values, n, g)) for g in groups.names) for n in categories),
        default=0.0,
    )
    # a balance nets to zero: a diamond on the baseline says nothing
    balanced = all(abs(t) <= BALANCED * gross for t in nets)
    if totals and not share and (len(series) > 1 or below) and not balanced:
        series.append(_totals(total_name, nets, diamonds=below, lettered=lettered))
    option: dict[str, Any] = {
        "grid": grid(horizontal=False),
        "xAxis": _scenario_axis(categories),
        # room past the stacks for the totals lettered over and under them
        # room past the stacks for the totals lettered over and under them;
        # shares end at a hundred
        "yAxis": (
            {**value_axis(unit), "max": 100}
            if share
            else {
                **value_axis(unit),
                "boundaryGap": [TOTALS_ROOM if below else 0, TOTALS_ROOM],
            }
        ),
        "tooltip": STACK_TOOLTIP if len(groups.names) > 1 else BAR_TOOLTIP,
        "series": series,
    }
    names = [s["name"] for s in series if s.get("role") != "total" or below]
    if len(names) > 1:
        option["legend"] = legend(names)
    return Drawn(option, _bar_height(len(categories)))


def _scenario_bars(
    values: dict[tuple[str, str], float], categories: list[str], unit: str | None
) -> Drawn:
    """One bar per scenario in the scenario's own colour, its value lettered."""
    data = [
        {
            "name": n,
            "value": number(sum(v for (m, _g), v in values.items() if m == n)),
            "colorKey": color_key(NETWORK, n),
        }
        for n in categories
    ]
    option: dict[str, Any] = {
        "grid": grid(horizontal=False),
        "xAxis": _scenario_axis(categories),
        "yAxis": value_axis(unit),
        "tooltip": BAR_TOOLTIP,
        "series": [
            {
                "type": "bar",
                "name": "total",
                "colorBy": "data",
                "barMaxWidth": BAR_MAX_WIDTH,
                "data": data,
            }
        ],
    }
    return Drawn(option, _bar_height(len(categories)))


def _scenario_axis(categories: list[str]) -> dict[str, Any]:
    """The category axis of the scenarios, tagged so the client names them."""
    axis = category_axis(categories, horizontal=False)
    axis["dimension"] = NETWORK
    return axis


def _totals(
    name: str, totals: list[float], *, diamonds: bool, lettered: bool
) -> dict[str, Any]:
    """The scatter of each scenario's net total over its stack."""
    return {
        "type": "scatter",
        "name": name,
        "role": "total",
        # with nothing below zero the total sits on the bar's top: lettered
        # over a dot the house style hides (a symbol-less point letters nothing)
        "symbol": "diamond" if diamonds else "circle",
        "symbolSize": DIAMOND_SIZE if diamonds else 2,
        "bare": not diamonds,
        "z": 5,
        "label": {"show": lettered, "position": "top", "distance": 6},
        # a total below zero letters under its diamond, clear of the stack above
        "data": [
            {"value": number(t), "label": {"position": "bottom"}}
            if t < 0
            else number(t)
            for t in totals
        ],
    }


def _bar_height(categories: int) -> int:
    """A scenario bar chart is one height whatever the count: the bars narrow;
    a pair or three sit a step lower, as the few-bars fit draws them."""
    few = categories <= FEW_SCENARIOS
    return clamp_height(DEFAULT_HEIGHT - FEW_LOWER_PX if few else DEFAULT_HEIGHT)


def waterfall(
    start: tuple[str, float],
    steps: list[tuple[str, float]],
    end: tuple[str, float],
    groups: Groups,
    unit: str | None,
) -> Drawn | None:
    """A bridge from one scenario's total to another's, one step per group's
    change; None when a running total would cross zero, where a footing
    cannot carry the step (the caller draws the stacked change instead).
    """
    (first, first_total), (last, last_total) = start, end
    running = first_total
    bases: list[float] = [0.0]
    heights: list[float] = [first_total]
    for _name, delta in steps:
        low, high = sorted((running, running + delta))
        if low < 0 < high or running < 0:
            return None
        bases.append(low)
        heights.append(high - low)
        running += delta
    if running < 0 or first_total < 0:
        return None
    bases.append(0.0)
    heights.append(last_total)
    categories = [first, *[name for name, _ in steps], last]
    items: list[dict[str, Any]] = [
        {
            "name": first,
            "value": number(first_total),
            "delta": number(first_total),
            "total": True,
            "colorKey": color_key(NETWORK, first),
        }
    ]
    items.extend(
        {
            "name": name,
            "value": number(height),
            "delta": number(delta),
            "colorKey": groups.key(name),
        }
        for (name, delta), height in zip(steps, heights[1:-1], strict=True)
    )
    items.append(
        {
            "name": last,
            "value": number(last_total),
            "delta": number(last_total),
            "total": True,
            "colorKey": color_key(NETWORK, last),
        }
    )
    axis = category_axis(categories, horizontal=False)
    # every running total, each step's foot and top among them
    feet = bases[1:-1]
    tops = [b + h for b, h in zip(feet, heights[1:-1], strict=True)]
    reached = [first_total, last_total, *feet, *tops]
    cut = _axis_break(min(reached), max(reached))
    option: dict[str, Any] = {
        "grid": grid(horizontal=False),
        "xAxis": axis,
        "yAxis": {**value_axis(unit), **({"breaks": [cut]} if cut else {})},
        "tooltip": {"trigger": "item"},
        "series": [
            {
                "type": "bar",
                "name": "base",
                "role": "base",
                "stack": "bridge",
                "silent": True,
                "barMaxWidth": BAR_MAX_WIDTH * 1.5,
                "itemStyle": {"color": "transparent", "borderWidth": 0},
                "data": [number(b) for b in bases],
            },
            {
                "type": "bar",
                "name": "change",
                "role": "step",
                "stack": "bridge",
                "colorBy": "data",
                "barMaxWidth": BAR_MAX_WIDTH * 1.5,
                "label": {"show": True, "position": "top", "distance": 4},
                "data": items,
            },
        ],
    }
    return Drawn(option, clamp_height(DEFAULT_HEIGHT))


def _axis_break(low: float, high: float) -> dict[str, Any] | None:
    """The value axis' break for a waterfall running between `low` and
    `high`: from a short foot over zero to a round value under `low`, when
    every total sits within `BREAK_SHARE` of the lowest; None otherwise."""
    span = high - low
    if low <= 0 or span <= 0 or span >= BREAK_SHARE * low:
        return None
    step = 10 ** math.floor(math.log10(span))
    # half the span of room under the lowest total, rounded down to the step
    end = math.floor((low - span / 2) / step) * step
    return {"start": number(step), "end": number(end), "gap": BREAK_GAP}


def dots(
    values: dict[tuple[str, str], float],
    networks: Sequence[str],
    rows: list[str],
    row_dimension: str,
    unit: str | None,
    *,
    zero_line: bool = False,
) -> Drawn:
    """A Cleveland dot plot: one row per group, one dot per scenario on it,
    a rule from each row's lowest to its highest dot.

    Rows run top to bottom in the order given; a row a scenario lacks has no
    dot there.
    """
    series: list[dict[str, Any]] = []
    ranges: list[list[dict[str, Any]]] = []
    for row in rows:
        present = [values[(n, row)] for n in networks if (n, row) in values]
        if len(present) > 1 and min(present) != max(present):
            ranges.append(
                [{"coord": [min(present), row]}, {"coord": [max(present), row]}]
            )
    rule: dict[str, Any] = {
        "type": "scatter",
        "name": "range",
        "role": "range",
        "silent": True,
        "data": [],
        "markLine": {"symbol": "none", "silent": True, "data": ranges},
    }
    if zero_line:
        rule["markLine"]["data"] = [*ranges, {"xAxis": 0, "role": "zero"}]
    series.append(rule)
    series.extend(
        {
            "type": "scatter",
            "name": network,
            "role": "scenario",
            "symbol": "circle",
            "symbolSize": DOT_SIZE,
            "z": 4,
            "colorKey": color_key(NETWORK, network),
            # the value last, where the binding reads a point's number
            "encode": {"x": 1, "y": 0},
            "data": [
                [row, number(values[(network, row)])]
                for row in rows
                if (network, row) in values
            ],
        }
        for network in networks
    )
    axis = category_axis(rows, horizontal=True)
    axis["splitLine"] = {"show": True}
    axis["dimension"] = row_dimension
    option: dict[str, Any] = {
        "grid": grid(horizontal=True),
        "xAxis": {**value_axis(unit, horizontal=True), "scale": not zero_line},
        "yAxis": axis,
        "tooltip": {"trigger": "item"},
        "series": series,
        "legend": legend(list(networks)),
    }
    height = DOT_BASE_PX + DOT_ROW_PX * len(rows)
    return Drawn(option, clamp_height(height))


def scenario_lines(
    curves: dict[str, list[tuple[float | str, float]]],
    networks: Sequence[str],
    unit: str | None,
    *,
    x_name: str,
    categories: list[str] | None = None,
) -> Drawn:
    """One line per scenario over a shared x: a value axis of `x_name`
    (a duration curve's share of the year) or, with `categories`, a
    category axis (calendar months)."""
    series = [
        {
            "type": "line",
            "name": network,
            "role": "scenario",
            "showSymbol": categories is not None,
            "symbolSize": 5,
            "sampling": "lttb",
            "colorKey": color_key(NETWORK, network),
            "data": [[x, number(v)] for x, v in curves.get(network, [])],
        }
        for network in networks
        if network in curves
    ]
    x_axis: dict[str, Any]
    if categories is None:
        x_axis = {
            "type": "value",
            "name": x_name,
            "nameLocation": "middle",
            "nameGap": 26,
            "min": 0,
            "max": 100,
        }
    else:
        x_axis = category_axis(categories, horizontal=False)
        x_axis["boundaryGap"] = False
    option: dict[str, Any] = {
        "grid": grid(horizontal=False, x_title=categories is None),
        "xAxis": x_axis,
        "yAxis": value_axis(unit),
        "tooltip": LINE_TOOLTIP,
        "series": series,
        "legend": legend([n for n in networks if n in curves]),
    }
    return Drawn(option, clamp_height(DEFAULT_HEIGHT + 20))


@dataclass(frozen=True)
class Indicator:
    """One scorecard row: its name, unit, the value per scenario, and whether
    a lower value is the better one (it shades a fall green)."""

    name: str
    unit: str | None
    values: dict[str, float]
    lower_is_better: bool | None
    text: dict[str, str]
    unit_text: str = ""
    """The unit the row's cells read in, scaled to its largest (`bn EUR`)."""


def scorecard(
    indicators: list[Indicator], networks: Sequence[str], reference: str
) -> Drawn:
    """Indicators down, scenarios across: each cell the value, lettered, and
    shaded by its change against the reference on a diverging ramp whose ends
    say better and worse; an indicator with no better side stays neutral."""
    data: list[dict[str, Any]] = []
    rows = [i.name for i in indicators]
    for y, indicator in enumerate(indicators):
        base = indicator.values.get(reference)
        for x, network in enumerate(networks):
            if network not in indicator.values:
                continue
            value = indicator.values[network]
            change = (
                None
                if base is None or base == 0
                else (value - base) / abs(base) * 100.0
            )
            # the diverging ramp runs blue to red: a better value shades blue
            worse = 0.0
            if change is not None and indicator.lower_is_better is not None:
                worse = change if indicator.lower_is_better else -change
            data.append(
                {
                    "value": [
                        x,
                        y,
                        round(max(-CARD_SATURATES, min(CARD_SATURATES, worse)), 3),
                    ],
                    "change": None if change is None else round(change, 3),
                    "label": {"formatter": indicator.text.get(network, "")},
                    "indicator": indicator.name,
                    "network": network,
                    "unit": indicator.unit,
                    "raw": number(value),
                }
            )
    x_axis = _scenario_axis(list(networks))
    x_axis["position"] = "top"
    y_axis = category_axis(rows, horizontal=True)
    y_axis["dimension"] = "indicator"
    y_axis["data"] = [
        {"value": i.name, "unit": i.unit_text} if i.unit_text else i.name
        for i in indicators
    ]
    option: dict[str, Any] = {
        "grid": {**grid(horizontal=True), "top": 40, "bottom": 8},
        "xAxis": x_axis,
        "yAxis": y_axis,
        "tooltip": {"trigger": "item"},
        "visualMap": {
            "role": "scorecard",
            "type": "continuous",
            "show": False,
            "dimension": 2,
            "min": -CARD_SATURATES,
            "max": CARD_SATURATES,
            "colorKey": {"dimension": "value", "value": "diverging"},
        },
        "series": [
            {
                "type": "heatmap",
                "name": "scorecard",
                "role": "scorecard",
                "label": {"show": True},
                "data": data,
            }
        ],
    }
    return Drawn(option, clamp_height(CARD_BASE_PX + CARD_ROW_PX * len(rows)))


def panelled(panels: list[tuple[str, Drawn]], dimension: str, *, columns: int) -> Drawn:
    """`panels` side by side on one chart, each on its own grid and its own
    value axis (each keeps its unit), titled by its panel value, with its own
    legend under it: the groups of one sector are not another's."""
    count = len(panels)
    cols = max(1, min(columns, count))
    width = PANEL_CARD_PX / cols
    legends = [
        (option.get("legend") or {}).get("data", [])
        for option in (d.option for _v, d in panels)
    ]
    rows_of = [_legend_rows(names, width) for names in legends]
    grids: list[dict[str, Any]] = []
    titles: list[dict[str, Any]] = []
    boxes: list[dict[str, Any]] = []
    x_axes: list[dict[str, Any]] = []
    y_axes: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    notes: list[str] = []
    top = 0
    for start in range(0, count, cols):
        band = range(start, min(start + cols, count))
        legend_px = max(rows_of[i] for i in band) * LEGEND_ROW_PX
        for i in band:
            value, drawn = panels[i]
            col = i - start
            left: str | int = f"{_pct(100.0 * col / cols)}%" if col else _INSET_PX
            grids.append(
                {
                    "left": left,
                    "width": f"{_pct(100.0 / cols - _RIGHT_PCT)}%",
                    "top": top + PANEL_TITLE_PX + PANEL_UNIT_PX,
                    "height": PANEL_PX,
                    "containLabel": True,
                }
            )
            titles.append(
                {
                    "text": value,
                    "labelKey": {"dimension": dimension, "value": value},
                    "left": left,
                    "top": top,
                }
            )
            if legends[i]:
                boxes.append(
                    {
                        "type": "plain",
                        "data": legends[i],
                        "left": left,
                        "top": top + _PANEL_PLOT_PX,
                        "width": f"{_pct(100.0 / cols - _RIGHT_PCT)}%",
                        "panel": True,
                    }
                )
            option = drawn.option
            x_axis, y_axis = dict(option["xAxis"]), dict(option["yAxis"])
            x_axis["gridIndex"] = y_axis["gridIndex"] = i
            _room_for_labels(x_axis, y_axis)
            if x_axis.get("type") == "category" and cols > 1:
                slot = int(width / max(1, len(x_axis["data"]))) - 6
                x_axis["axisLabel"] = {
                    **x_axis.get("axisLabel", {}),
                    "width": max(slot, PANEL_LABEL_PX),
                    "overflow": "truncate",
                    # a tilted label runs past its slot, so it keeps a name's length
                    **(
                        {"rotate": 30, "width": PANEL_TILTED_PX}
                        if slot < PANEL_LABEL_PX
                        else {}
                    ),
                }
            x_axes.append(x_axis)
            y_axes.append(y_axis)
            for item in option["series"]:
                copy = dict(item)
                copy["xAxisIndex"] = copy["yAxisIndex"] = i
                if "stack" in copy:
                    copy["stack"] = f"{copy['stack']}-{i}"
                series.append(copy)
            notes.extend(f"{value}: {note}" for note in drawn.notes)
        top += _PANEL_PLOT_PX + legend_px + PANEL_GAP_PX
    out: dict[str, Any] = {
        "title": titles,
        "grid": grids,
        "xAxis": x_axes,
        "yAxis": y_axes,
        "tooltip": panels[0][1].option.get("tooltip", BAR_TOOLTIP),
        "series": series,
    }
    if boxes:
        out["legend"] = boxes
    # small multiples grow past a single chart's height: each panel keeps its size
    return Drawn(out, int(min(PANELS_MAX_PX, max(MIN_HEIGHT, top))), notes)


def _room_for_labels(x_axis: dict[str, Any], y_axis: dict[str, Any]) -> None:
    """Headroom on the panel's value axis for the bar's outward value label,
    and ticks that hide rather than overlap on a narrow panel."""
    for axis, room in ((x_axis, _LABEL_ROOM_ALONG), (y_axis, _LABEL_ROOM_UP)):
        if axis.get("type") != "value":
            continue
        axis["boundaryGap"] = [0, room]
        axis["axisLabel"] = {**axis.get("axisLabel", {}), "hideOverlap": True}


def _legend_rows(names: list[str], width: float) -> int:
    """How many rows `names` wrap into across `width` px, estimated high from
    the raw ids (display names are about as long)."""
    if not names:
        return 0
    rows, used = 1, 0.0
    for name in names:
        item = LEGEND_SWATCH_PX + LEGEND_CHAR_PX * len(name)
        if used and used + item > width:
            rows, used = rows + 1, 0.0
        used += item
    return rows


def _pct(value: float) -> str:
    return f"{round(value, 4):g}"
