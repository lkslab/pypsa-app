"""The snapshot axis of a flat record: its horizon, steps and weights.

Functions over a `RecordReader`, whose `snapshots`, `horizon` and `steps` are the
typed door onto them. A step's weight is the sum of the `generators` snapshot
weighting over its snapshots, the weighting every bucket mean divides by.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

import pandas as pd

from recordstats.time import Window, step_expr, window_conditions

if TYPE_CHECKING:
    from datetime import datetime

    from recordstats.reader import RecordReader
    from recordstats.time import Step

# Spacing assumed for a single-snapshot horizon, which has none to read.
_FALLBACK_SPACING_HOURS = 1.0


class Horizon(TypedDict):
    """The whole axis: ISO start, ISO end (one spacing past the last) and count."""

    start: str
    end: str
    count: int


@dataclass(frozen=True)
class StepAxis:
    """The buckets of a stepped read, ascending.

    `start` labels each bucket (ISO of its first snapshot on a timestamp axis, the
    index value otherwise), `weight` is its summed `generators` weighting and `first`
    its first snapshot itself.
    """

    step: Step
    start: list[str]
    weight: list[float]
    first: list[object]


def axis(reader: RecordReader) -> pd.DataFrame:
    """The whole snapshot axis, one `snapshot` column, distinct and ascending."""
    view = reader.snapshot_axis
    return reader.query(f"SELECT DISTINCT snapshot FROM {view} ORDER BY snapshot")  # noqa: S608


def horizon(frame: pd.DataFrame, *, is_datetime: bool) -> Horizon | None:
    """The horizon of the axis `frame`, `None` when it is empty."""
    if frame.empty:
        return None
    count = len(frame)
    if not is_datetime:
        # One past the last value, matching the frontend's `(t - start) / (end - start)`
        return Horizon(
            start=str(frame["snapshot"].iloc[0]),
            end=str(int(frame["snapshot"].iloc[-1]) + 1),
            count=count,
        )
    snapshots = pd.to_datetime(frame["snapshot"])
    axis_start = snapshots.iloc[0]
    if count > 1:
        spacing = snapshots.diff().dropna().median()
    else:
        spacing = pd.Timedelta(hours=_FALLBACK_SPACING_HOURS)
    axis_end = snapshots.iloc[-1] + spacing
    return Horizon(start=axis_start.isoformat(), end=axis_end.isoformat(), count=count)


def effective_step(step: Step | None, *, is_datetime: bool) -> Step:
    """`step` or `"all"`, a non-timestamp axis coercing any other to `"snapshot"`."""
    resolved: Step = step if step is not None else "all"
    if not is_datetime and resolved != "all":
        return "snapshot"
    return resolved


def bucketed_axis(reader: RecordReader, window: Window) -> pd.DataFrame:
    """`(snapshot, step_start, weight)`, window-filtered on a timestamp axis.

    `weight` is the snapshot's `generators` weighting.
    """
    view = reader.snapshot_axis
    weightings = reader.snapshot_weightings
    where, params = window_conditions("s.snapshot", window)
    expr = step_expr("s.snapshot", window)
    query = (
        f"SELECT s.snapshot AS snapshot, {expr} AS step_start, "  # noqa: S608
        f"w.generators AS weight FROM {view} s "
        f"JOIN {weightings} w ON s.snapshot = w.snapshot {where} "
        "ORDER BY s.snapshot"
    )
    return reader.query(query, params)


def horizon_weight(reader: RecordReader) -> float:
    """The sum of the `generators` weighting over the whole axis."""
    view = reader.snapshot_weightings
    frame = reader.query(f"SELECT COALESCE(SUM(generators), 0.0) AS weight FROM {view}")  # noqa: S608
    return float(frame["weight"].iloc[0])


def _native(value: object, *, is_datetime: bool) -> object:
    if is_datetime:
        return pd.Timestamp(value)
    item = getattr(value, "item", None)
    return item() if callable(item) else value


def steps_metadata(
    bucketed: pd.DataFrame, window: Window
) -> tuple[StepAxis, dict[object, str]]:
    """The step axis plus a `step_start -> step label` mapping, steps ascending.

    The mapping key is the `step_start` value a grouped query groups by (the truncated
    bucket, the raw snapshot for `step="snapshot"`, `0` for `step="all"`), so results
    can be labelled without touching `snapshot` again. `"all"` is one bucket labelled
    with the axis's first value and weighted by its summed `weight`. An integer axis
    labels every other bucket by its index value too.
    """
    if bucketed.empty:
        return StepAxis(step=window.step, start=[], weight=[], first=[]), {}

    first_snapshot = bucketed["snapshot"].iloc[0]
    if window.step == "all":
        first_label = (
            pd.Timestamp(first_snapshot).isoformat()
            if window.is_datetime
            else str(first_snapshot)
        )
        axis_all = StepAxis(
            step="all",
            start=[first_label],
            weight=[float(bucketed["weight"].sum())],
            first=[_native(first_snapshot, is_datetime=window.is_datetime)],
        )
        return axis_all, {0: first_label}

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
    first_by_label = working.groupby("_label")["snapshot"].min()
    labels = list(order["_label"])
    stepped = StepAxis(
        step=window.step,
        start=labels,
        weight=[float(weight_by_label[label]) for label in labels],
        first=[
            _native(first_by_label[label], is_datetime=window.is_datetime)
            for label in labels
        ],
    )
    step_start_to_label = dict(zip(order["step_start"], order["_label"], strict=True))
    return stepped, step_start_to_label


def bucket(
    reader: RecordReader,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> tuple[Window, StepAxis, dict[object, str]]:
    """The window `step`, `start` and `end` name, with its buckets and labels."""
    is_datetime = reader.snapshot_is_timestamp
    window = Window(
        is_datetime=is_datetime,
        step=effective_step(step, is_datetime=is_datetime),
        start=start,
        end=end,
    )
    stepped, by_start = steps_metadata(bucketed_axis(reader, window), window)
    return window, stepped, by_start
