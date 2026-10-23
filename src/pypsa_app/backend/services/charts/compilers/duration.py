"""Duration curves: each series sorted descending over the share of snapshots,
with the mean and threshold shares marked on request."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any

import numpy as np

from pypsa_app.backend.schemas.charts import DEFAULT_HEIGHT
from pypsa_app.backend.services.charts.compilers.axes import (
    LINE_TOOLTIP,
    TOTAL,
    Drawn,
    grid,
    legend,
    value_axis,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key, series_groups
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.schemas.charts import DurationMarks, Encoding

MAX_POINTS = 500
_MIN_GRID = 2
# Mark lines closer than this share of the value range would print their
# labels over each other, so the threshold shares go to the notes instead.
LABEL_GAP = 0.08
# A curve's detail is its distinct levels at this share of the largest value;
# the plot takes `_PLOT_BASE` px plus `_PLOT_PER_LEVEL` per level, so a flat
# or few-step curve sits in a narrow plot (the client centres it when the card
# is wider; past the card it fills it).
LEVEL_SHARE = 0.02
_PLOT_BASE = 300
_PLOT_PER_LEVEL = 20


def duration(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    *,
    marks: DurationMarks | None = None,
) -> Drawn:
    """One descending curve per `enc.series` value over 0-100 % of snapshots.

    Every curve is interpolated onto one shared grid of at most `MAX_POINTS`
    shares, so series of different lengths (or networks with different
    snapshot counts) sit on the same axis. `marks` draws a series' mean and
    its thresholds as horizontal mark lines; each is labelled on a single
    curve, and the shares go to the notes when several curves would overlap.
    The mean and the shares count snapshots, not their weights, like the axis.
    """
    curves: list[tuple[str, np.ndarray]] = []
    for name, part in series_groups(frame, enc):
        values = part["value"].to_numpy(dtype=float)
        values = np.sort(values[np.isfinite(values)])[::-1]
        if not len(values):
            msg = f"series {name!r} has no values to sort"
            raise ChartRenderError(msg)
        curves.append((name, values))
    points = max(_MIN_GRID, min(MAX_POINTS, max(len(v) for _, v in curves)))
    shares = np.linspace(0.0, 100.0, points)
    series: list[dict[str, Any]] = []
    notes: list[str] = []
    for name, values in curves:
        own = np.linspace(0.0, 100.0, len(values)) if len(values) > 1 else None
        sampled = (
            np.interp(shares, own, values)
            if own is not None
            else np.full(points, values[0])
        )
        series.append(
            {
                "type": "line",
                "name": name,
                "showSymbol": False,
                "emphasis": {"focus": "series"},
                "colorKey": color_key(enc.series or TOTAL, name),
                "data": [
                    [round(float(s), 3), round(float(v), 6)]
                    for s, v in zip(shares, sampled, strict=True)
                ],
            }
        )
        if marks is not None:
            line, unprinted = _mark_line(values, marks, labelled=len(curves) == 1)
            series[-1]["markLine"] = line
            prefix = f"{name}: " if len(curves) > 1 else ""
            notes.extend(f"{prefix}{text}" for text in unprinted)
    option: dict[str, Any] = {
        "grid": grid(horizontal=False, x_title=True),
        "xAxis": {
            "type": "value",
            "min": 0,
            "max": 100,
            "name": "Share of snapshots (%)",
            "nameLocation": "middle",
            "nameGap": 26,
            "axisLine": {"onZero": False},
            "splitLine": {"show": False},
        },
        "yAxis": value_axis(unit),
        "tooltip": LINE_TOOLTIP,
        "series": series,
    }
    if enc.series is not None:
        option["legend"] = legend([name for name, _ in curves])
    option["plotWidth"] = _PLOT_BASE + _PLOT_PER_LEVEL * detail([v for _, v in curves])
    return Drawn(option, DEFAULT_HEIGHT, notes)


def detail(curves: list[np.ndarray]) -> int:
    """The most distinct levels any curve steps through, each level
    `LEVEL_SHARE` of the largest magnitude wide: 1 for a flat curve, 2 for
    one step, many for a smooth or spiky one."""
    top = max((float(np.max(np.abs(v))) for v in curves), default=0.0)
    if top == 0:
        return 1
    size = LEVEL_SHARE * top
    return max(len(np.unique(np.round(v / size))) for v in curves)


def _share_texts(values: np.ndarray, marks: DurationMarks) -> list[str]:
    """One line per threshold: the share of snapshots at or above / below it."""
    above = [f"≥ {t:g}: {_share(values >= t):.0f} % of snapshots" for t in marks.above]
    below = [f"≤ {t:g}: {_share(values <= t):.0f} % of snapshots" for t in marks.below]
    return above + below


def _share(hit: np.ndarray) -> float:
    return 100.0 * float(hit.sum()) / len(hit)


def _mark_line(
    values: np.ndarray, marks: DurationMarks, *, labelled: bool
) -> tuple[dict[str, Any], list[str]]:
    """The series' mark lines: a dashed mean (named for the client to print
    with its quantity) and a dotted line per threshold whose name is its
    whole label; and the threshold texts left off the chart, because several
    curves share it or the lines sit too close for their labels."""
    data: list[dict[str, Any]] = []
    mean = round(float(values.mean()), 6)
    if marks.mean:
        data.append({"yAxis": mean, "name": "mean", "lineStyle": {"type": "dashed"}})
    thresholds = [*marks.above, *marks.below]
    levels = [*([mean] if marks.mean else []), *thresholds]
    printed = labelled and not _crowded(levels, values)
    texts = _share_texts(values, marks)
    for t, text in zip(thresholds, texts, strict=True):
        data.append(
            {
                "yAxis": t,
                "name": text,
                "lineStyle": {"type": "dotted"},
                "label": {"show": printed, "formatter": "{b}"},
            }
        )
    line = {
        "silent": True,
        "symbol": "none",
        "animation": False,
        "label": {"show": labelled},
        "data": data,
    }
    return line, [] if printed else texts


def _crowded(levels: list[float], values: np.ndarray) -> bool:
    """Whether two of `levels` sit within `LABEL_GAP` of the value range."""
    low = min(float(values.min()), 0.0)
    high = max(float(values.max()), 0.0)
    span = high - low or 1.0
    return any((b - a) / span < LABEL_GAP for a, b in pairwise(sorted(levels)))
