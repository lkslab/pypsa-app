"""Shared window/step machinery for the map lens' time-varying queries.

Bucketing, windowing and step-selection helpers used by `map.frames`, the plot
kinds and `map.catalog`, kept in one module so they share one definition of a step, a
window and a horizon. `network_map_snapshots` also serves the
`/map/snapshots` route directly, the whole axis the map's time strip scrubs
over.

The step and window types live in `recordstats.time`. A step is one of
`"all"`, `"M"`, `"W"`, `"D"`, `"snapshot"`. A record whose snapshot axis is not
a timestamp supports only `"all"` and `"snapshot"`. A step's weight is the
sum of the `generators` snapshot weighting over its snapshots, the weighting
every bucket mean divides by.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

import pandas as pd

from pypsa_app.backend.services.statistics.support import require_flat_record
from recordstats.time import step_expr, window_conditions
from recordstats.views import record_sql

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats.time import Step, Window
    from recordstats.views import RecordSQL

__all__ = [
    "MapFrameSteps",
    "MapHorizon",
    "MapSnapshots",
    "axis",
    "bucketed_axis",
    "effective_step",
    "horizon",
    "horizon_weight",
    "network_map_snapshots",
    "steps_metadata",
]

# `end - start`, for a single-snapshot horizon, has no real spacing to read.
_FALLBACK_SPACING_HOURS = 1.0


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


def horizon(axis: pd.DataFrame, *, is_datetime: bool) -> MapHorizon | None:
    """The whole axis' horizon, its start, end and snapshot count."""
    if axis.empty:
        return None
    count = len(axis)
    if not is_datetime:
        # One past the last value, matching the frontend's `(t - start) / (end - start)`
        return MapHorizon(
            start=str(axis["snapshot"].iloc[0]),
            end=str(int(axis["snapshot"].iloc[-1]) + 1),
            count=count,
        )
    snapshots = pd.to_datetime(axis["snapshot"])
    axis_start = snapshots.iloc[0]
    if count > 1:
        spacing = snapshots.diff().dropna().median()
    else:
        spacing = pd.Timedelta(hours=_FALLBACK_SPACING_HOURS)
    axis_end = snapshots.iloc[-1] + spacing
    return MapHorizon(
        start=axis_start.isoformat(), end=axis_end.isoformat(), count=count
    )


class MapSnapshots(TypedDict):
    datetime: bool
    horizon: MapHorizon | None
    snapshots: list[str]


def network_map_snapshots(record_path: Path) -> MapSnapshots:
    """The record's whole snapshot axis, one entry per snapshot, ascending.

    ISO (`pd.Timestamp.isoformat()`) on a timestamp axis, the index value
    itself otherwise (an integer axis is positional, its values are its
    labels). `horizon` matches `horizon()` exactly.
    """
    with record_sql(record_path) as sql:
        require_flat_record(sql)
        is_datetime = sql.snapshot_is_timestamp
        values = axis(sql)
        map_horizon = horizon(values, is_datetime=is_datetime)
        snapshots = (
            [pd.Timestamp(value).isoformat() for value in values["snapshot"]]
            if is_datetime
            else [str(value) for value in values["snapshot"]]
        )
        return MapSnapshots(
            datetime=is_datetime, horizon=map_horizon, snapshots=snapshots
        )


def effective_step(step: Step | None, *, is_datetime: bool) -> Step:
    """`step`, defaulting to `"all"` and coerced off a non-timestamp axis.

    `None` reads as `"all"`. Off a non-timestamp axis `"all"` stays `"all"`
    and every other step is coerced to `"snapshot"`.
    """
    resolved = step if step is not None else "all"
    if not is_datetime and resolved != "all":
        return "snapshot"
    return resolved


def bucketed_axis(sql: RecordSQL, window: Window) -> pd.DataFrame:
    """`(snapshot, step_start, weight)`, window-filtered on a timestamp axis.

    `weight` is the snapshot's `generators` weighting.
    """
    view = sql.snapshot_axis
    weightings = sql.snapshot_weightings
    where, params = window_conditions("s.snapshot", window)
    expr = step_expr("s.snapshot", window)
    query = (
        f"SELECT s.snapshot AS snapshot, {expr} AS step_start, "  # noqa: S608
        f"w.generators AS weight FROM {view} s "
        f"JOIN {weightings} w ON s.snapshot = w.snapshot {where} "
        "ORDER BY s.snapshot"
    )
    return sql.query(query, params)


def horizon_weight(sql: RecordSQL) -> float:
    """The sum of the `generators` weighting over the whole axis."""
    view = sql.snapshot_weightings
    frame = sql.query(f"SELECT COALESCE(SUM(generators), 0.0) AS weight FROM {view}")  # noqa: S608
    return float(frame["weight"].iloc[0])


def steps_metadata(
    bucketed: pd.DataFrame, window: Window
) -> tuple[MapFrameSteps, dict[object, str]]:
    """Step metadata plus a `step_start -> step label` mapping, steps ascending.

    The mapping key is the same `step_start` value a grouped output-sum query
    groups by (the truncated bucket, the raw snapshot for `step="snapshot"`,
    or the constant `0` for `step="all"`), so its result can be labelled
    without touching `snapshot` again.

    `"all"` is one bucket over the whole of `bucketed`, labelled with the
    axis's first value (ISO of the first snapshot on a timestamp axis, the
    first index value otherwise) and weighted by its summed `weight`. An
    integer axis labels every other bucket by its index value too.
    """
    if bucketed.empty:
        return MapFrameSteps(start=[], weight=[]), {}

    if window.step == "all":
        first_label = (
            pd.Timestamp(bucketed["snapshot"].iloc[0]).isoformat()
            if window.is_datetime
            else str(bucketed["snapshot"].iloc[0])
        )
        steps_meta = MapFrameSteps(
            start=[first_label], weight=[float(bucketed["weight"].sum())]
        )
        return steps_meta, {0: first_label}

    if window.is_datetime:
        label_of = {
            value: pd.Timestamp(value).isoformat()
            for value in bucketed["step_start"].unique()
        }
        working = bucketed.assign(_label=bucketed["step_start"].map(label_of))
    else:
        working = bucketed.assign(_label=bucketed["step_start"].astype(str))

    order = (
        working[["step_start", "_label"]].drop_duplicates().sort_values("step_start")
    )
    weight_by_label = working.groupby("_label")["weight"].sum()
    labels = list(order["_label"])
    steps_meta = MapFrameSteps(
        start=labels, weight=[float(weight_by_label[label]) for label in labels]
    )
    step_start_to_label = dict(zip(order["step_start"], order["_label"], strict=True))
    return steps_meta, step_start_to_label
