"""Market metrics: revenue, market value and bus prices.

Mirrors pypsa's `n.statistics.revenue`, `market_value` and `prices`. The price
of a bus is its `marginal_price` output series; a bus the record holds no price
for reads 0, as pypsa's `reindex(fill_value=0)` does.

- `revenue` is `clip(sign * p<port>) * marginal_price(bus of the port)` per asset
  port and snapshot, weighted by `objective` (no period weighting). `direction`
  clips the dispatch before the price multiplies it: `input` at 0 from above,
  `output` from below, `both` not at all.
- `market_value` is revenue over `|operation|`. pypsa forces the denominator's
  options: `generators` weights, `at_port=[0]`, no `bus_carrier`, the query's
  carrier filter and grouping. The default `groupby_time` is `mean`.
- `prices` is a bus's `sum(objective * w * price) / sum(objective * w)` per
  period (pypsa sums across periods, the registered `prices-per-period`
  divergence). `w` is the bus's withdrawal per snapshot under `load` weighting,
  where a bus no asset withdraws from counts 1 and a bus that withdraws nothing
  has no price, and 1 under `time`. A group's price combines its buses as
  `sum(price * b) / sum(b)` with `b = sum(objective * w)`. With a `step` the
  numerator and denominator are bucketed first and divided per bucket, as
  `market_value` divides its bucketed revenue and operation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from pypsa_app.backend.services.statistics import operation
from pypsa_app.backend.services.statistics.aggregate import (
    bucketed_weightings,
    dimension_columns,
    empty_values,
    group_sql,
)
from pypsa_app.backend.services.statistics.assets import (
    STAT_PORTS_ANY,
    Computation,
    lit,
    prepare,
    same_key,
)
from pypsa_app.backend.services.statistics.query import (
    COMPONENTS,
    StatisticsFilters,
    StatisticsQuery,
)

if TYPE_CHECKING:
    import pandas as pd


__all__ = ["market_value", "market_value_unit", "prices", "prices_unit", "revenue"]

# The clip applied to the signed dispatch `x` of one asset in one snapshot,
# before the price multiplies it. Unlike the energy balance's clips, neither
# side is a magnitude.
_DIRECTION_CLIP = {
    "input": "LEAST({x}, 0.0)",
    "output": "GREATEST({x}, 0.0)",
    "both": "{x}",
}


# -- prices of a bus ----------------------------------------------------------

STAT_PRICE = "stat_price"


def _price_view(ctx: Computation) -> str:
    """The `stat_price` view: every bus price, its scenario never shared (NULL).

    A price row of a stochastic record may hold for every scenario, which a
    join would have to express as an `OR`, and DuckDB plans a left join with an
    `OR` in its condition as a nested loop. Crossing the shared rows with the
    scenario list instead leaves a plain equality.
    """
    sql = ctx.sql
    output = sql.output("marginal_price")
    if sql.meta.stochastic:
        body = (
            "SELECT name, snapshot, period, scenario, value "  # noqa: S608
            f'FROM "{output}" WHERE scenario IS NOT NULL UNION ALL '
            "SELECT m.name, m.snapshot, m.period, sc.scenario, m.value "
            f'FROM "{output}" m CROSS JOIN "{sql.scenario_weightings}" sc '
            "WHERE m.scenario IS NULL"
        )
    else:
        body = (
            "SELECT name, snapshot, period, NULL::VARCHAR AS scenario, value "  # noqa: S608
            f'FROM "{output}"'
        )
    sql.query(
        f"CREATE OR REPLACE VIEW {STAT_PRICE} AS SELECT b.bid, s.* "  # noqa: S608
        f"FROM ({body}) s JOIN {ctx.buses} b ON b.name = s.name"
    )
    return STAT_PRICE


def _same_period_scenario(ctx: Computation, left: str, right: str) -> str:
    """Join conditions matching `left` to `right` on period and scenario.

    A key the record never varies is dropped (`same_key`), which keeps the
    joins over a full-year series from hashing NULLs.
    """
    meta = ctx.sql.meta
    period = same_key(f"{left}.period", f"{right}.period", varies=meta.multi_period)
    scenario = same_key(f"{left}.scenario", f"{right}.scenario", varies=meta.stochastic)
    return f"{period} AND {scenario}"


# -- revenue -----------------------------------------------------------------


def _revenue_pieces(ctx: Computation) -> list[str]:
    """The priced dispatch of every asset port, as one relation.

    The ports are unioned first and the price joined once, over the port number
    alone: joined per port type, every join would probe the whole price series
    again, and with the port's strings along it costs several times as much.
    """
    price = _price_view(ctx)
    clip = _DIRECTION_CLIP[ctx.query.direction or "both"]
    pieces = []
    for c in ctx.components:
        for port in operation.component_ports(ctx, c):
            signed = clip.format(x="p.sign * o.value")
            pieces.append(
                operation.dispatch(
                    ctx, c, operation.dispatch_variable(c, port), signed, port
                )
            )
    if not pieces:
        return []
    union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
    return [
        (
            "SELECT u.pid AS pid, u.period AS period, u.snapshot AS snapshot, "  # noqa: S608
            "u.value * COALESCE(mp.value, 0.0) AS value "
            f"FROM ({union}) u LEFT JOIN {price} mp "
            "ON mp.bid = u.bid AND mp.snapshot = u.snapshot "
            f"AND {_same_period_scenario(ctx, 'mp', 'u')}"
        )
    ]


def revenue(ctx: Computation) -> pd.DataFrame:
    """Net revenue per asset port, the dispatch priced at its bus."""
    return operation.grouped(ctx, _revenue_pieces(ctx), "sum", "objective")


# -- market value ------------------------------------------------------------


def _denominator_query(ctx: Computation) -> StatisticsQuery:
    """The query pypsa forces on the market value's denominator."""
    filters = ctx.query.filters.model_copy(update={"at_port": [0], "bus_carrier": None})
    groupby = False if ctx.groupby is None else list(ctx.groupby)
    return ctx.query.model_copy(update={"filters": filters, "groupby": groupby})


def _operation_frame(ctx: Computation) -> pd.DataFrame:
    """`|operation|` over the denominator's own `stat_ports`, `generators` weighted."""
    pieces = [
        operation.dispatch(
            ctx, c, operation.operation_variable(ctx, c), "abs(o.value)", None
        )
        for c in ctx.components
    ]
    return operation.grouped(ctx, pieces, "mean")


def market_value(ctx: Computation) -> pd.DataFrame:
    """Revenue over the operation of the same group, mean over time by default."""
    numerator = operation.grouped(ctx, _revenue_pieces(ctx), "mean", "objective")
    # `prepare` rebuilds `stat_ports`, so the numerator is fetched first.
    denominator_ctx = prepare(
        ctx.sql,
        _denominator_query(ctx),
        ctx.components,
        None,
        check_groupby=False,
    )
    denominator = _operation_frame(denominator_ctx)
    keys = [c for c in numerator.columns if c != "value"]
    both = numerator.merge(denominator, on=keys, suffixes=("_revenue", "_operation"))
    with np.errstate(divide="ignore", invalid="ignore"):
        value = both["value_revenue"].to_numpy(float) / both[
            "value_operation"
        ].to_numpy(float)
    return both[keys].assign(value=value)


def market_value_unit(_ctx: Computation) -> str:
    """pypsa labels a market value per unit of the operational variable."""
    return "currency / operational unit"


# -- prices ------------------------------------------------------------------


def _bus_carriers(bus_carrier: str | list[str] | None) -> list[str] | None:
    if bus_carrier is None:
        return None
    return [bus_carrier] if isinstance(bus_carrier, str) else list(bus_carrier)


def _priced_spine(ctx: Computation) -> str:
    """Every (bus, scenario, snapshot) with its objective weight and price.

    Only the query's window, and `bucket` is the step bucket (`0` without a step).
    """
    sql = ctx.sql
    query = ctx.query
    wanted = _bus_carriers(query.filters.bus_carrier)
    where = (
        ""
        if wanted is None
        else f" WHERE carrier IN ({', '.join(lit(c) for c in wanted) or 'NULL'})"
    )
    scenario = "sc.scenario" if sql.meta.stochastic else "NULL::VARCHAR"
    cross = f'CROSS JOIN "{sql.scenario_weightings}" sc' if sql.meta.stochastic else ""
    price = _price_view(ctx)
    return (
        "SELECT s.bus AS bus, s.bus_carrier AS bus_carrier, s.scenario AS scenario, "  # noqa: S608
        "s.period AS period, s.snapshot AS snapshot, s.bucket AS bucket, "
        "s.objective AS objective, COALESCE(mp.value, 0.0) AS price FROM ("
        "SELECT b.name AS bus, b.bid AS bid, b.carrier AS bus_carrier, "
        f"{scenario} AS scenario, sw.period AS period, sw.snapshot AS snapshot, "
        "sw.objective AS objective, sw.bucket AS bucket "
        f"FROM (SELECT name, bid, carrier FROM {ctx.buses}{where}) b CROSS JOIN "
        f"({bucketed_weightings(ctx, query.step, query.window)}) sw {cross}) s "
        f"LEFT JOIN {price} mp ON mp.bid = s.bid AND mp.snapshot = s.snapshot "
        f"AND {_same_period_scenario(ctx, 'mp', 's')}"
    )


def _withdrawal_weights(ctx: Computation, spine: str) -> str:
    """`spine` with `w`: a bus's withdrawal, or 1 where no asset can withdraw."""
    query = ctx.query
    wanted = _bus_carriers(query.filters.bus_carrier)
    withdrawn = prepare(
        ctx.sql,
        StatisticsQuery(
            metric="withdrawal",
            networks=query.networks,
            groupby=["bus"],
            filters=StatisticsFilters(bus_carrier=wanted, at_port="all"),
            groupby_time="none",
        ),
        COMPONENTS,
        ("bus",),
        check_groupby=False,
    )
    pieces = operation.balance_pieces(withdrawn, "withdrawal")
    union = (
        " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
        if pieces
        else empty_values(withdrawn)
    )
    return (
        "SELECT s.*, CASE WHEN s.bus IN "  # noqa: S608
        f"(SELECT DISTINCT bus FROM {STAT_PORTS_ANY}) "
        "THEN COALESCE(wd.w, 0.0) ELSE 1.0 END AS w "
        f"FROM ({spine}) s LEFT JOIN (SELECT scenario, period, bus, snapshot, "
        f"SUM(value) AS w FROM ({union}) GROUP BY ALL) wd "
        "ON wd.bus = s.bus AND wd.snapshot = s.snapshot "
        f"AND {_same_period_scenario(ctx, 'wd', 's')}"
    )


def _per_bus_columns(ctx: Computation) -> list[str]:
    meta = ctx.sql.meta
    return [
        *(["period"] if meta.multi_period else []),
        *(["scenario"] if meta.stochastic else []),
    ]


def _step_column(ctx: Computation) -> str | None:
    return None if ctx.query.step is None else "step"


def _series(ctx: Computation) -> pd.DataFrame:
    """Every bus's raw price per snapshot (`groupby_time="none"`)."""
    spine = _priced_spine(ctx)
    lead = ", ".join(_per_bus_columns(ctx))
    return ctx.sql.query(
        f"SELECT {lead + ', ' if lead else ''}bus AS name, snapshot, "  # noqa: S608
        f"price AS value FROM ({spine}) ORDER BY ALL"
    )


def _mean_relation(spine: str, column: str, *, step: bool = False) -> str:
    """Per-bus `column` (`a` or `b`) as a values relation for `group_sql`.

    A bus has no asset carrier: pypsa's `carrier` Bus column is the bus carrier.
    """
    return (
        "SELECT NULL::VARCHAR AS component, scenario, period, bus AS name, "  # noqa: S608
        "bus, bus_carrier, bus_carrier AS carrier, "
        f"{'bucket AS step, ' if step else ''}{column} AS value FROM ({spine})"
    )


def prices(ctx: Computation) -> pd.DataFrame:
    """Objective- and load-weighted bus prices, per period (and scenario).

    A `step` buckets the numerator `sum(objective * w * price)` and the
    denominator `sum(objective * w)` per bus, then divides them per bucket, the
    rule the other composite metrics follow. A `window` drops snapshots first.
    """
    query = ctx.query
    if query.groupby_time == "none":
        return _series(ctx)

    spine = _priced_spine(ctx)
    if query.weighting == "load":
        spine = _withdrawal_weights(ctx, spine)
    else:
        spine = f"SELECT *, 1.0 AS w FROM ({spine})"  # noqa: S608
    per_bus = (
        "SELECT period, scenario, bus, bus_carrier, bucket, "  # noqa: S608
        "SUM(objective * w * price) AS a, SUM(objective * w) AS b "
        f"FROM ({spine}) GROUP BY ALL"
    )
    lead = _per_bus_columns(ctx)
    step = _step_column(ctx)
    if ctx.groupby is None:
        select = ", ".join(
            [
                *lead,
                "bus AS name",
                *(["bucket AS step"] if step else []),
                "a / b AS value",
            ]
        )
        return ctx.sql.query(f"SELECT {select} FROM ({per_bus}) ORDER BY ALL")  # noqa: S608
    relation = {c: _mean_relation(per_bus, c, step=step is not None) for c in "ab"}
    numerator = ctx.sql.query(group_sql(ctx, relation["a"], step))
    denominator = ctx.sql.query(group_sql(ctx, relation["b"], step))
    keys = [c for c in dimension_columns(ctx, step) if c != "component"]
    both = numerator.drop(columns="component").merge(
        denominator.drop(columns="component"), on=keys, suffixes=("_a", "_b")
    )
    return both[keys].assign(value=both["value_a"] / both["value_b"])


def prices_unit(_ctx: Computation) -> str:
    """pypsa labels a price per MWh."""
    return "currency / MWh"
