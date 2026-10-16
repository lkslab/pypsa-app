"""The step and window machinery the statistics engine buckets time with.

A step is one of `"all"`, `"M"`, `"W"`, `"D"`, `"snapshot"`. `Window` pairs a step
with an optional snapshot window, and `step_expr` and `window_conditions` turn it
into DuckDB SQL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from datetime import datetime

__all__ = ["Step", "Window", "step_expr", "to_naive_utc", "window_conditions"]

Step = Literal["all", "M", "W", "D", "snapshot"]

# DuckDB `date_trunc` unit per timestamp step. `snapshot` and `all` truncate
# to nothing (`all` is instead the constant `0` `step_expr` returns).
_TRUNC_UNIT: dict[Step, str] = {"M": "month", "W": "week", "D": "day"}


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
    """DuckDB expression truncating `column` to the window's step bucket start.

    `"all"` collapses every row into the constant bucket `0`, regardless of
    axis kind. `M`/`W`/`D` truncate on a timestamp axis. Anything else (a
    non-timestamp axis, or `"snapshot"`) reads the bare column.
    """
    if window.step == "all":
        return "0"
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
