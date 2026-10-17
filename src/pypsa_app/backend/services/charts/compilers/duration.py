"""Duration curves: each series sorted descending over the share of snapshots."""

from __future__ import annotations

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

    from pypsa_app.backend.schemas.charts import Encoding

MAX_POINTS = 500
_MIN_GRID = 2


def duration(frame: pd.DataFrame, enc: Encoding, unit: str | None) -> Drawn:
    """One descending curve per `enc.series` value over 0-100 % of snapshots.

    Every curve is interpolated onto one shared grid of at most `MAX_POINTS`
    shares, so series of different lengths (or networks with different
    snapshot counts) sit on the same axis.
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
    return Drawn(option, DEFAULT_HEIGHT)
