"""Shared window/step machinery for the map lens' time-varying queries.

Bucketing, windowing and step-selection helpers used by `map_frames` today and
by `map_sources` later, kept in one module so both share one definition of a
step, a window and a horizon.

A step is one of `"snapshot"`, `"h"`, `"D"`, `"W"`. A record whose snapshot
axis is not a timestamp supports only `"snapshot"`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Literal, TypedDict

import pandas as pd

if TYPE_CHECKING:
    from datetime import datetime

    from pypsa_app.backend.services.record import RecordSQL

__all__ = [
    "STEP_HOURS",
    "MapFrameSteps",
    "MapHorizon",
    "Step",
    "Window",
    "axis",
    "bucketed_axis",
    "effective_step",
    "horizon",
    "pick_step",
    "step_expr",
    "steps_metadata",
    "to_naive_utc",
    "window_conditions",
]

Step = Literal["snapshot", "h", "D", "W"]

STEP_HOURS: dict[Step, float] = {"snapshot": 1.0, "h": 1.0, "D": 24.0, "W": 168.0}

# DuckDB `date_trunc` unit per timestamp step. `snapshot` truncates to nothing.
_TRUNC_UNIT: dict[Step, str] = {"h": "hour", "D": "day", "W": "week"}

_HOUR_THRESHOLD = 72.0
_DAY_THRESHOLD = 24.0 * 90.0

# `end - start`, for a single-snapshot horizon, has no real spacing to read.
_FALLBACK_SPACING_HOURS = 1.0


def pick_step(span_hours: float, *, is_datetime: bool) -> Step:
    """The default step for a horizon spanning `span_hours`.

    Always `"snapshot"` off a non-timestamp axis. Otherwise hourly up to 72h,
    daily up to 90 days, weekly beyond.
    """
    if not is_datetime:
        return "snapshot"
    if span_hours <= _HOUR_THRESHOLD:
        return "h"
    if span_hours <= _DAY_THRESHOLD:
        return "D"
    return "W"


class MapHorizon(TypedDict):
    start: str
    end: str
    count: int


class MapFrameSteps(TypedDict):
    start: list[str]
    weight: list[float]


def axis(sql: RecordSQL) -> pd.DataFrame:
    """The whole snapshot axis, one `snapshot` column, ordered ascending."""
    view = sql.snapshot_axis
    return sql.query(f"SELECT snapshot FROM {view} ORDER BY snapshot")  # noqa: S608


def horizon(
    axis: pd.DataFrame, *, is_datetime: bool
) -> tuple[MapHorizon | None, float]:
    """The whole axis' horizon and its span in hours (0 for a non-timestamp axis)."""
    if axis.empty:
        return None, 0.0
    count = len(axis)
    if not is_datetime:
        return MapHorizon(start="0", end=str(count), count=count), 0.0
    snapshots = pd.to_datetime(axis["snapshot"])
    axis_start = snapshots.iloc[0]
    if count > 1:
        spacing = snapshots.diff().dropna().median()
    else:
        spacing = pd.Timedelta(hours=_FALLBACK_SPACING_HOURS)
    axis_end = snapshots.iloc[-1] + spacing
    span_hours = (axis_end - axis_start).total_seconds() / 3600.0
    horizon = MapHorizon(
        start=axis_start.isoformat(), end=axis_end.isoformat(), count=count
    )
    return horizon, span_hours


def effective_step(step: Step | None, *, is_datetime: bool, span_hours: float) -> Step:
    if not is_datetime:
        return "snapshot"
    if step is not None:
        return step
    return pick_step(span_hours, is_datetime=True)


def to_naive_utc(value: datetime) -> datetime:
    """`value` converted to UTC with tzinfo dropped, unchanged if already naive.

    The snapshot axis is a naive TIMESTAMP. DuckDB compares a TIMESTAMPTZ
    against it through its own session time zone, not necessarily UTC, so an
    aware bound must be normalised before binding.
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class Window:
    """The step and optional snapshot window shared by every bucketing query."""

    is_datetime: bool
    step: Step
    start: datetime | None
    end: datetime | None


def step_expr(column: str, window: Window) -> str:
    """DuckDB expression truncating `column` to the window's step bucket start."""
    if window.is_datetime and window.step in _TRUNC_UNIT:
        return f"date_trunc('{_TRUNC_UNIT[window.step]}', {column})"
    return column


def window_conditions(column: str, window: Window) -> tuple[str, dict[str, object]]:
    """A `WHERE` clause and its bind params windowing `column`.

    Empty off a non-timestamp axis, where the window is never applied. Aware
    bounds are normalised to naive UTC before binding.
    """
    if not window.is_datetime:
        return "", {}
    conditions = []
    params: dict[str, object] = {}
    if window.start is not None:
        conditions.append(f"{column} >= $start")
        params["start"] = to_naive_utc(window.start)
    if window.end is not None:
        conditions.append(f"{column} < $end")
        params["end"] = to_naive_utc(window.end)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    return where, params


def bucketed_axis(sql: RecordSQL, window: Window) -> pd.DataFrame:
    """`(snapshot, position, step_start)`, window-filtered on a timestamp axis.

    `position` is the 0-based rank in the whole (unfiltered) axis, meaningful
    only off a non-timestamp axis, where the window is never applied.
    """
    view = sql.snapshot_axis
    where, params = window_conditions("snapshot", window)
    expr = step_expr("snapshot", window)
    query = (
        "SELECT snapshot, row_number() OVER (ORDER BY snapshot) - 1 AS position, "  # noqa: S608
        f"{expr} AS step_start FROM {view} {where} ORDER BY snapshot"
    )
    return sql.query(query, params)


def steps_metadata(
    bucketed: pd.DataFrame, *, is_datetime: bool
) -> tuple[MapFrameSteps, dict[object, str]]:
    """Step metadata plus a `step_start -> step label` mapping, steps ascending.

    The mapping key is the same `step_start` value a grouped output-sum query
    groups by (the truncated bucket, or the raw snapshot itself for
    `step="snapshot"`), so its result can be labelled without touching
    `snapshot` again.
    """
    if bucketed.empty:
        return MapFrameSteps(start=[], weight=[]), {}

    if is_datetime:
        label_of = {
            value: pd.Timestamp(value).isoformat()
            for value in bucketed["step_start"].unique()
        }
        working = bucketed.assign(_label=bucketed["step_start"].map(label_of))
    else:
        working = bucketed.assign(_label=bucketed["position"].astype(str))

    order = (
        working[["step_start", "_label"]].drop_duplicates().sort_values("step_start")
    )
    weight_by_label = working.groupby("_label").size()
    labels = list(order["_label"])
    steps_meta = MapFrameSteps(
        start=labels, weight=[float(weight_by_label[label]) for label in labels]
    )
    step_start_to_label = dict(zip(order["step_start"], order["_label"], strict=True))
    return steps_meta, step_start_to_label
