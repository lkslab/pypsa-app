"""Heatmaps: time on x, one row per series value, colour by value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.backend.services.charts.compilers.axes import (
    TOTAL,
    Drawn,
    clamp_height,
)
from pypsa_app.backend.services.charts.compilers.frames import label, number

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.services.charts.spec import Encoding

ROW_PX = 28
CHROME_PX = 120


def _tick_labels(raw_steps: pd.Series) -> list[str] | None:
    """Short labels for time steps: the date alone for whole days, else date and hour.

    None for anything but timestamps, or when the short form would repeat.
    """
    if not pd.api.types.is_datetime64_any_dtype(raw_steps):
        return None
    stamps = pd.DatetimeIndex(raw_steps)
    whole_days = bool((stamps == stamps.normalize()).all())
    fmt = "%Y-%m-%d" if whole_days else "%Y-%m-%d %H:%M"
    out = [t.strftime(fmt) for t in stamps]
    return out if len(set(out)) == len(out) else None


def heatmap(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    *,
    steps: Sequence[Any] | None = None,
) -> Drawn:
    """One cell per (time step, series value) with a value.

    The visualMap carries `colorKey: {dimension: "value", value: ...}`
    instead of colours: `sequential` for non-negative data, `diverging` once
    the data crosses zero, and the client applies the theme's ramp. `steps`, when
    given, fixes the x order; otherwise it is the frame's own order, sorted for
    timestamps and numbers.
    """
    assert enc.x is not None  # noqa: S101
    raw_steps = (
        pd.Series(list(steps)) if steps is not None else frame[enc.x].drop_duplicates()
    )
    if steps is None and (
        pd.api.types.is_datetime64_any_dtype(raw_steps)
        or pd.api.types.is_numeric_dtype(raw_steps)
    ):
        raw_steps = raw_steps.sort_values()
    step_labels = [label(v) for v in raw_steps]
    shown = _tick_labels(raw_steps) or step_labels
    step_index = {s: i for i, s in enumerate(step_labels)}
    if enc.series is None:
        members = [TOTAL]
        rows = pd.Series(TOTAL, index=frame.index)
    else:
        members = [label(v) for v in frame[enc.series].drop_duplicates()]
        rows = frame[enc.series].map(label)
    member_index = {m: i for i, m in enumerate(members)}
    data: list[list[Any]] = []
    for x, row, value in zip(frame[enc.x], rows, frame["value"], strict=True):
        cell = number(value)
        if cell is not None:
            data.append([step_index[label(x)], member_index[row], cell])
    present = [c[2] for c in data]
    low, high = (min(present), max(present)) if present else (0.0, 0.0)
    diverging = low < 0 < high
    ramp = "diverging" if diverging else "sequential"
    if diverging:
        bound = max(-low, high)
        low, high = -bound, bound
    visual_map: dict[str, Any] = {
        "type": "continuous",
        "min": low,
        "max": high,
        "calculable": True,
        "orient": "horizontal",
        "left": "center",
        "bottom": 0,
        "colorKey": {"dimension": "value", "value": ramp},
    }
    if unit:
        # The binding formats the end labels (a function), appending this unit.
        visual_map["unit"] = unit
    option: dict[str, Any] = {
        "grid": {"left": 8, "right": 24, "top": 24, "bottom": 64, "containLabel": True},
        "tooltip": {"trigger": "item"},
        "xAxis": {
            "type": "category",
            "data": shown,
            "splitArea": {"show": True},
            "axisLabel": {"hideOverlap": True},
        },
        "yAxis": {"type": "category", "data": members, "inverse": True},
        "visualMap": visual_map,
        "series": [{"type": "heatmap", "data": data, "emphasis": {"focus": "self"}}],
    }
    return Drawn(option, clamp_height(CHROME_PX + ROW_PX * len(members)))
