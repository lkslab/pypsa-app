"""Facets: one frame fanned out into panels on ECharts grids with shared axes."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.backend.schemas.charts import Encoding
from pypsa_app.backend.services.charts.compilers.axes import (
    Drawn,
    clamp_height,
    legend,
)
from pypsa_app.backend.services.charts.compilers.bars import bar_layout, bars
from pypsa_app.backend.services.charts.compilers.duration import duration
from pypsa_app.backend.services.charts.compilers.frames import (
    label,
    series_groups,
    x_labels,
)
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.charts import DurationMarks

MAX_PANELS = 9

TITLE_PX = 24
UNIT_PX = 20
PANEL_PX = 200
GAP_PX = 12
_CELL_PX = TITLE_PX + UNIT_PX + PANEL_PX + GAP_PX
_MARGIN_PX = 8
# Grid width left empty to the right of each panel, in percent of the chart.
_RIGHT_PCT = 3.0

# Label width of a full-width category axis; a panel gets its share per column.
_LABEL_PX = 150
# The first column keeps this inset from the canvas edge, as a lone grid does.
_INSET_PX = 8
# The card width panels are fitted to, and what a panel's value labels take.
_CARD_PX = 688
_VALUE_LABELS_PX = 40
# A category slot at least this wide letters its label flat, wrapped to the
# slot; a narrower one tilts and truncates it.
_FLAT_SLOT_PX = 56

_BAR_FORMS = ("bar", "stacked_bar")
_ZERO_FORMS = ("bar", "stacked_bar", "area")
_FORMS = (*_BAR_FORMS, "line", "area", "duration_curve")
_STEPS = (1.0, 2.0, 5.0, 10.0)
_TARGET_INTERVALS = 5


def facet_panels(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    form: str,
    *,
    order: Sequence[str] | None = None,
    marks: DurationMarks | None = None,
    shared_axes: bool = True,
) -> Drawn:
    """`frame` split on `enc.facet` into one panel per value, on one chart.

    Panels run in `order` when given, else first-seen. Value axes share one
    rounded extent and categories come from the whole frame, so panels
    compare; with `shared_axes` off each panel keeps its own value axis and
    unit, for panels whose scales differ by nature (one sector beside
    another). `marks` go to every duration-curve panel.
    """
    facet = enc.facet
    if facet is None or facet not in frame.columns:
        msg = f"cannot facet on {facet!r}: the statistic has no such column"
        raise ChartRenderError(msg)
    if form not in _FORMS:
        msg = f"form {form!r} does not facet; use one of {', '.join(_FORMS)}"
        raise ChartRenderError(msg)
    values = _panel_values(frame, facet, order)
    if len(values) > MAX_PANELS:
        msg = (
            f"{len(values)} panels on {facet!r} exceed the {MAX_PANELS} a chart "
            f"draws; filter {facet} to fewer values"
        )
        raise ChartRenderError(msg)

    inner = Encoding(x=enc.x, series=enc.series, time=enc.time)
    labelled = frame[facet].map(label)
    drawn = [
        _draw_panel(
            frame[labelled == value].drop(columns=facet),
            frame,
            enc,
            inner,
            unit,
            form,
            marks,
        )
        for value in values
    ]

    count = len(values)
    cols = 1 if count == 1 else 2 if count in (2, 4) else 3
    rows = math.ceil(count / cols)
    options = [d.option for d in drawn]
    horizontal = form in _BAR_FORMS and options[0]["xAxis"]["type"] == "value"
    value_key = "xAxis" if horizontal else "yAxis"
    other_key = "yAxis" if horizontal else "xAxis"

    grids: list[dict[str, Any]] = []
    titles: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    for i, (value, option) in enumerate(zip(values, options, strict=True)):
        row, col = divmod(i, cols)
        left: str | int = f"{_pct(100.0 * col / cols)}%" if col else _INSET_PX
        top = row * _CELL_PX
        grids.append(
            {
                "left": left,
                "width": f"{_pct(100.0 / cols - _RIGHT_PCT)}%",
                "top": top + TITLE_PX + UNIT_PX,
                "height": PANEL_PX,
                "containLabel": True,
            }
        )
        titles.append(
            {
                "text": value,
                "labelKey": {"dimension": facet, "value": value},
                "left": left,
                "top": top,
            }
        )
        for axis in (option["xAxis"], option["yAxis"]):
            axis["gridIndex"] = i
        if cols > 1 and not horizontal and option["xAxis"]["type"] == "category":
            option["xAxis"]["axisLabel"] = _panel_label(
                cols, len(option["xAxis"]["data"])
            )
        if cols > 1 and horizontal and option["yAxis"]["type"] == "category":
            option["yAxis"]["axisLabel"] = {
                **option["yAxis"].get("axisLabel", {}),
                "width": _LABEL_PX // cols,
                "overflow": "truncate",
            }
        for item in option["series"]:
            item["xAxisIndex"] = item["yAxisIndex"] = i
            if "stack" in item:
                item["stack"] = f"{item['stack']}-{i}"
            series.append(item)
        bottom_row = i + cols >= count
        keeps_unit = (bottom_row if horizontal else col == 0) or not shared_axes
        if not keeps_unit:
            option[value_key]["name"] = ""
        if form == "duration_curve" and not bottom_row:
            option[other_key]["name"] = ""

    _share_value_axes(options, value_key, form, shared=shared_axes)
    _share_time_axes(options)

    out: dict[str, Any] = {
        "title": titles,
        "grid": grids,
        "xAxis": [o["xAxis"] for o in options],
        "yAxis": [o["yAxis"] for o in options],
        "tooltip": options[0]["tooltip"],
        "series": series,
    }
    if enc.series is not None:
        out["legend"] = legend([name for name, _ in series_groups(frame, inner)])
    return Drawn(out, clamp_height(rows * _CELL_PX + _MARGIN_PX), _notes(values, drawn))


def _notes(values: list[str], drawn: list[Drawn]) -> list[str]:
    """Every panel's notes, each prefixed with the panel it is about."""
    return [
        f"{value}: {note}"
        for value, d in zip(values, drawn, strict=True)
        for note in d.notes
    ]


def _panel_values(
    frame: pd.DataFrame, facet: str, order: Sequence[str] | None
) -> list[str]:
    seen = list(dict.fromkeys(label(v) for v in frame[facet]))
    if order is None:
        return seen
    wanted = [v for v in dict.fromkeys(order) if v in seen]
    return wanted + [v for v in seen if v not in wanted]


def _draw_panel(
    part: pd.DataFrame,
    whole: pd.DataFrame,
    enc: Encoding,
    inner: Encoding,
    unit: str | None,
    form: str,
    marks: DurationMarks | None,
) -> Drawn:
    if form in _BAR_FORMS:
        order, _ = bar_layout(whole, enc)
        return bars(part, inner, unit, stacked=form == "stacked_bar", categories=order)
    if form in ("line", "area"):
        names = None if enc.time else x_labels(whole, enc)
        return lines(part, inner, unit, area=form == "area", categories=names)
    return duration(part, inner, unit, marks=marks)


def _panel_label(cols: int, categories: int) -> dict[str, Any]:
    """Category labels that fit a 1/cols-wide panel: flat and wrapped to their
    slot when it has room, else tilted and truncated."""
    panel = _CARD_PX * (1 / cols - _RIGHT_PCT / 100) - _VALUE_LABELS_PX
    slot = int(panel / max(1, categories))
    if slot >= _FLAT_SLOT_PX:
        return {
            "interval": 0,
            "width": slot - _INSET_PX,
            "overflow": "break",
            "lineHeight": 14,
        }
    return {
        "interval": 0,
        "width": _LABEL_PX // cols,
        "overflow": "truncate",
        "rotate": 30,
    }


def _pct(value: float) -> str:
    return f"{round(value, 4):g}"


def _points(item: dict[str, Any]) -> list[tuple[Any, float]]:
    """A series' `(x key, value)` points, missing values dropped."""
    out: list[tuple[Any, float]] = []
    for i, d in enumerate(item["data"]):
        if isinstance(d, dict):
            key, v = i, d.get("value")
        elif isinstance(d, list):
            key, v = d[0], d[1]
        else:
            key, v = i, d
        if v is not None:
            out.append((key, float(v)))
    return out


def _extent(options: list[dict[str, Any]], form: str) -> tuple[float, float] | None:
    """The lowest and highest value any panel draws, stacks summed per x."""
    lows: list[float] = []
    highs: list[float] = []
    for option in options:
        stacks: dict[tuple[str, Any], list[float]] = {}
        for item in option["series"]:
            for key, v in _points(item):
                if "stack" in item:
                    slot = stacks.setdefault((item["stack"], key), [0.0, 0.0])
                    slot[0 if v < 0 else 1] += v
                else:
                    lows.append(v)
                    highs.append(v)
        for neg, pos in stacks.values():
            lows.append(neg)
            highs.append(pos)
    if not lows:
        return None
    low, high = min(lows), max(highs)
    if form in _ZERO_FORMS:
        low, high = min(low, 0.0), max(high, 0.0)
    return low, high


def _nice_bounds(low: float, high: float) -> tuple[float, float, float]:
    """`low`, `high` rounded outward to a 1/2/5 x 10^k step, and that step."""
    span = high - low or abs(high) or 1.0
    raw = span / _TARGET_INTERVALS
    magnitude = 10.0 ** math.floor(math.log10(raw))
    step = next(s * magnitude for s in _STEPS if s * magnitude >= raw * (1 - 1e-9))
    lo = round(math.floor(low / step + 1e-9) * step, 12)
    hi = round(math.ceil(high / step - 1e-9) * step, 12)
    return (lo, hi, step) if lo < hi else (lo, round(lo + step, 12), step)


def _share_value_axes(
    options: list[dict[str, Any]], key: str, form: str, *, shared: bool
) -> None:
    for option in options:
        for axis in (option["xAxis"], option["yAxis"]):
            if axis["type"] == "value":
                axis["axisLabel"] = {**axis.get("axisLabel", {}), "hideOverlap": True}
    if not shared:
        return
    extent = _extent(options, form)
    if extent is None:
        return
    low, high, step = _nice_bounds(*extent)
    for option in options:
        option[key]["min"] = low
        option[key]["max"] = high
        option[key]["interval"] = step


def _share_time_axes(options: list[dict[str, Any]]) -> None:
    """One time range on every panel, when the panels' ranges overlap.

    Panels over disjoint times (one per period) each keep their own axis: a
    shared one would squeeze every panel's days into the whole decade.
    """
    if options[0]["xAxis"].get("type") != "time":
        return
    spans = []
    for option in options:
        stamps = [
            pd.Timestamp(key) for item in option["series"] for key, _ in _points(item)
        ]
        if stamps:
            spans.append((min(stamps), max(stamps)))
    if not spans or max(s for s, _ in spans) > min(e for _, e in spans):
        return
    first = min(s for s, _ in spans).isoformat()
    last = max(e for _, e in spans).isoformat()
    for option in options:
        option["xAxis"]["min"] = first
        option["xAxis"]["max"] = last
