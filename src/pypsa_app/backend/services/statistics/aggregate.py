"""Time and group aggregation, all in DuckDB.

A metric hands over a relation of per-port values and gets back a tidy frame,
so pandas only ever sees grouped rows.

Time first: `weight_time` joins the values to `snapshot_weightings` on
`(period, snapshot)` and reduces the snapshot axis per period.

- `sum` is the weighted sum, sum(w * x).
- `mean` is sum(w * x) / sum(w), with sum(w) over every snapshot of the period
  (a record drops default-valued rows, so absent snapshots still weigh).
- `none` keeps every snapshot and applies no weight.

`step` buckets the axis (month, week, day, or the snapshot itself) and
reduces inside each bucket instead; a bucket is labelled by its first
snapshot, and an integer axis supports only `snapshot`. `window` drops
snapshots first, start inclusive and end exclusive. A composite metric buckets
each operand and then combines them per bucket.

Then groups: `group_ports` evaluates the groupers over the port rows and sums
the ports that land in one group. A NULL key drops the row. A NaN value adds
nothing to its group, as pandas' `groupby.sum` skips it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.services.statistics.assets import lit, same_key
from pypsa_app.backend.services.statistics.groupers import GROUPERS
from pypsa_app.backend.services.statistics.query import StatisticsQueryError
from pypsa_app.backend.services.statistics.time import Window, step_expr, to_naive_utc

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.statistics.assets import Computation
    from pypsa_app.backend.services.statistics.query import SnapshotWindow
    from pypsa_app.backend.services.statistics.time import Step

__all__ = [
    "bucketed_weightings",
    "dimension_columns",
    "empty_values",
    "first_buckets",
    "group_ports",
    "group_sql",
    "weight_time",
    "weight_time_ports",
    "window_sql",
]

# Columns of a values relation that identify the asset-port, in this order.
PORT_COLUMNS = (
    "component",
    "scenario",
    "period",
    "name",
    "bus",
    "bus_carrier",
    "carrier",
)

TimeMode = Literal["sum", "mean", "none"]
Weighting = Literal["objective", "generators", "stores", "unit"]

# `unit` weighs every snapshot 1, as pypsa does for start-up and shut-down costs.
_WEIGHT_SQL = {
    "objective": "objective",
    "generators": "generators",
    "stores": "stores",
    "unit": "1.0",
}

_SAFE_SUM = "COALESCE(SUM(CASE WHEN isnan(p.value) THEN NULL ELSE p.value END), 0.0)"


def dimension_columns(ctx: Computation, time_col: str | None = None) -> list[str]:
    """The frame's dimension columns, in frame order, `value` excluded."""
    meta = ctx.sql.meta
    cols = ["component"]
    if meta.multi_period:
        cols.append("period")
    if meta.stochastic:
        cols.append("scenario")
    cols.extend(ctx.groupby if ctx.groupby is not None else ("name",))
    if time_col is not None:
        cols.append(time_col)
    return cols


def group_sql(ctx: Computation, relation: str, time_col: str | None = None) -> str:
    """SQL grouping and summing `relation`'s per-port values.

    `relation` carries `PORT_COLUMNS` (and `time_col` when the time axis is
    kept) plus `value`. The result's columns are `dimension_columns` then
    `value`.
    """
    keys = ctx.groupby if ctx.groupby is not None else ("name",)
    expressions = {name: GROUPERS[name].sql for name in keys}
    select = ["p.component AS component"]
    meta = ctx.sql.meta
    if meta.multi_period:
        select.append("p.period AS period")
    if meta.stochastic:
        select.append("p.scenario AS scenario")
    select.extend(f"{expr} AS {name}" for name, expr in expressions.items())
    if time_col is not None:
        select.append(f"p.{time_col} AS {time_col}")
    not_null = " AND ".join(f"({expr}) IS NOT NULL" for expr in expressions.values())
    return (
        f"SELECT {', '.join(select)}, {_SAFE_SUM} AS value "  # noqa: S608
        f"FROM ({relation}) p LEFT JOIN {ctx.buses} b ON b.name = p.bus "
        f"WHERE {not_null} GROUP BY ALL ORDER BY ALL"
    )


def group_ports(
    ctx: Computation, relation: str, time_col: str | None = None
) -> pd.DataFrame:
    """The grouped frame of `relation`, fetched."""
    return ctx.sql.query(group_sql(ctx, relation, time_col))


def weight_time(
    ctx: Computation,
    values: str,
    *,
    weighting: Weighting,
    mode: TimeMode,
    step: Literal["M", "W", "D", "snapshot"] | None = None,
    window: SnapshotWindow | None = None,
    keys: tuple[str, ...] = PORT_COLUMNS,
) -> tuple[str, str | None]:
    """Reduce `values`' snapshot axis, and name the time column left over.

    `values` carries the `keys` (`PORT_COLUMNS` unless the caller reduces over a
    narrower key, see `weight_time_ports`), `snapshot` and `value`. Returns the
    relation, with the same columns bar `snapshot`, and the name of the time
    column it keeps: `snapshot` for `mode="none"`, `step` when bucketed, else
    `None`.
    """
    weights = (
        f"SELECT period, snapshot, {_WEIGHT_SQL[weighting]} AS w, bucket "  # noqa: S608
        f"FROM ({bucketed_weightings(ctx, step, window)})"
    )
    time_col: str | None
    time_expr: str | None
    if mode == "none":
        time_col = "snapshot" if step is None else "step"
        time_expr = "ws.snapshot" if step is None else "ws.bucket"
        value = "v.value"
        reduce = ""
        wsum = ""
    else:
        time_col = None if step is None else "step"
        time_expr = None if step is None else "ws.bucket"
        wsum = ", SUM(w) OVER (PARTITION BY period, bucket) AS wsum"
        weighted = "SUM(v.value * ws.w)"
        value = weighted if mode == "sum" else f"{weighted} / max(ws.wsum)"
        reduce = " GROUP BY ALL"
    port = ", ".join(f"v.{col}" for col in keys)
    select = f"{port}, " + (f"{time_expr} AS {time_col}, " if time_col else "")
    joined_period = same_key("ws.period", "v.period", varies=ctx.sql.meta.multi_period)
    relation = (
        f"SELECT {select}{value} AS value "  # noqa: S608
        f"FROM ({values}) v JOIN (SELECT *{wsum} FROM ({weights})) ws "
        f"ON ws.snapshot = v.snapshot AND {joined_period} {reduce}"
    )
    return relation, time_col


def weight_time_ports(
    ctx: Computation,
    values: str,
    *,
    weighting: Weighting,
    mode: TimeMode,
    step: Literal["M", "W", "D", "snapshot"] | None = None,
    window: SnapshotWindow | None = None,
) -> tuple[str, str | None]:
    """`weight_time` of `values` per port, as a relation of `PORT_COLUMNS`.

    `values` carries `pid` (the port's number in `stat_ports`) and `period`
    beside `snapshot` and `value`, and need not carry the port's strings. The
    reduction runs over those two integers alone and the strings are joined
    back once the rows have shrunk to one per port: carried through the joins
    over the full snapshot axis, seven string columns cost several times the
    arithmetic.
    """
    narrow, time_col = weight_time(
        ctx,
        f"SELECT pid, period, snapshot, value FROM ({values})",  # noqa: S608
        weighting=weighting,
        mode=mode,
        step=step,
        window=window,
        keys=("pid", "period"),
    )
    time = "" if time_col is None else f", r.{time_col} AS {time_col}"
    return (
        "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
        "r.period AS period, p.name AS name, p.bus AS bus, "
        f"p.bus_carrier AS bus_carrier, p.carrier AS carrier{time}, r.value AS value "
        f"FROM ({narrow}) r JOIN {ctx.ports} p ON p.pid = r.pid"
    ), time_col


def empty_values(ctx: Computation) -> str:
    """An empty values relation, for a query with nothing to count."""
    snapshot = "TIMESTAMP" if ctx.sql.snapshot_is_timestamp else "BIGINT"
    return (
        "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS scenario, "
        "NULL::BIGINT AS period, NULL::VARCHAR AS name, NULL::VARCHAR AS bus, "
        "NULL::VARCHAR AS bus_carrier, NULL::VARCHAR AS carrier, "
        f"NULL::BIGINT AS pid, NULL::{snapshot} AS snapshot, "
        "NULL::DOUBLE AS value WHERE FALSE"
    )


def bucketed_weightings(
    ctx: Computation, step: Step | None, window: SnapshotWindow | None
) -> str:
    """SQL of the snapshot weightings inside `window`, with each row's `bucket`.

    A bucket is the first snapshot (per period) of the row's calendar step, the
    snapshot itself for `snapshot`, and the constant `0` without a step. A
    calendar step needs a timestamp axis; an integer axis supports only
    `snapshot`.
    """
    base = (
        f'SELECT * FROM "{ctx.sql.snapshot_weightings}"'  # noqa: S608
        f"{window_sql(ctx, window)}"
    )
    if step is None:
        bucket = "0"
    elif step == "snapshot":
        bucket = "snapshot"
    elif not ctx.sql.snapshot_is_timestamp:
        msg = f"step: {step!r} needs timestamp snapshots, this network's are positions"
        raise StatisticsQueryError(msg)
    else:
        truncated = step_expr(
            "snapshot", Window(is_datetime=True, step=step, start=None, end=None)
        )
        bucket = f"MIN(snapshot) OVER (PARTITION BY period, {truncated})"
    return f"SELECT *, {bucket} AS bucket FROM ({base})"  # noqa: S608


def window_sql(ctx: Computation, window: SnapshotWindow | None) -> str:
    """A `WHERE` clause over `snapshot`, start inclusive and end exclusive."""
    if window is None or (window.start is None and window.end is None):
        return ""
    if not ctx.sql.snapshot_is_timestamp:
        msg = "window: needs timestamp snapshots, this network's are positions"
        raise StatisticsQueryError(msg)
    bounds = []
    if window.start is not None:
        start = to_naive_utc(window.start).isoformat()
        bounds.append(f"snapshot >= CAST({lit(start)} AS TIMESTAMP)")
    if window.end is not None:
        end = to_naive_utc(window.end).isoformat()
        bounds.append(f"snapshot < CAST({lit(end)} AS TIMESTAMP)")
    return " WHERE " + " AND ".join(bounds)


def first_buckets(
    ctx: Computation,
    step: Step | None,
    window: SnapshotWindow | None,
) -> str:
    """SQL `(period, step)`: each period's first bucket of the windowed axis."""
    return (
        "SELECT period, MIN(bucket) AS step "  # noqa: S608
        f"FROM ({bucketed_weightings(ctx, step, window)}) GROUP BY period"
    )
