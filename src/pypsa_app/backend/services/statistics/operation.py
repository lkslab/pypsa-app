"""Energy and operation metrics: balance, supply, withdrawal, transmission,
curtailment and capacity factor.

Mirrors pypsa's `n.statistics` of the same names. All of them weigh a snapshot
by `generators` (pypsa: "Generator weightings are factors for ... energy
balances"), Store and StorageUnit included, and read the dispatch of a port from
the record's long `output_p<port>` views, where an absent row is a zero.

- `energy_balance` is `sign * p<port>`, clipped per asset and snapshot by
  `direction` (`supply` below 0, `withdrawal` above 0 as a positive magnitude,
  `both` unclipped). `supply` and `withdrawal` are the same with one direction.
- `transmission` is the raw `p<port>` of the branches that join two buses of one
  bus carrier (`assets.transmission_branches`), first port by default.
- `curtailment` is `clip(p_max_pu * p_nom_opt - p, lower=0)` for the assets that
  carry a time-varying `p_max_pu` series. pypsa also counts an asset whose
  `p_max_pu` is static; that is a registered divergence.
- `capacity_factor` is `|operation|` over `optimal_capacity` of the same query,
  per group. The operation variable is `p0` for a Line or Transformer, `e` for a
  Store and `p` otherwise.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.services.statistics import capacity
from pypsa_app.backend.services.statistics.aggregate import (
    dimension_columns,
    empty_values,
    group_sql,
    weight_time_ports,
)
from pypsa_app.backend.services.statistics.assets import (
    BRANCH_COMPONENTS,
    ONE_PORT_COMPONENTS,
    check_bus_columns,
    in_scenario,
    lit,
    names_of,
    same_key,
    transmission_branches,
)
from pypsa_app.backend.services.statistics.query import COMPONENTS

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.record import RecordSQL
    from pypsa_app.backend.services.statistics.aggregate import TimeMode, Weighting
    from pypsa_app.backend.services.statistics.assets import Computation
    from pypsa_app.backend.services.statistics.query import StatisticsQuery

__all__ = [
    "balance_components",
    "balance_pieces",
    "capacity_factor",
    "component_ports",
    "curtailment",
    "dispatch",
    "dispatch_variable",
    "energy_balance",
    "energy_unit",
    "grouped",
    "operation_variable",
    "supply",
    "transmission",
    "transmission_components",
    "withdrawal",
]

# A group's capacity within this share of the sum of its magnitudes is zero: a
# branch's `+s` and `-s` over two ports sum to rounding noise in DuckDB, where
# pandas adds each port first and gets exactly 0.
_NOISE = 1e-9

Direction = Literal["supply", "withdrawal", "both"]

# The clip applied to the signed dispatch `x` of one asset in one snapshot.
_CLIP = {
    "supply": "GREATEST({x}, 0.0)",
    "withdrawal": "GREATEST(-({x}), 0.0)",
    "both": "{x}",
}


def balance_components(query: StatisticsQuery) -> tuple[str, ...]:
    """The components an energy balance counts: every type with a dispatch."""
    requested = query.filters.components
    return tuple(requested if requested is not None else COMPONENTS)


def transmission_components(query: StatisticsQuery) -> tuple[str, ...]:
    """The branch types asked for; any other type has no transmission."""
    requested = query.filters.components
    return tuple(
        c
        for c in (requested if requested is not None else sorted(BRANCH_COMPONENTS))
        if c in BRANCH_COMPONENTS
    )


def _time_mode(ctx: Computation, default: TimeMode) -> TimeMode:
    return ctx.query.groupby_time or default


def _reduced(
    ctx: Computation,
    values: str,
    mode: TimeMode,
    weighting: Weighting = "generators",
) -> tuple[str, str | None]:
    query = ctx.query
    return weight_time_ports(
        ctx,
        values,
        weighting=weighting,
        mode=mode,
        step=query.step,
        window=query.window,
    )


def grouped(
    ctx: Computation,
    pieces: list[str],
    default: TimeMode,
    weighting: Weighting = "generators",
) -> pd.DataFrame:
    """Reduce the union of per-component `pieces` over time, then group."""
    union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
    relation, time_col = _reduced(
        ctx,
        union if pieces else empty_values(ctx),
        _time_mode(ctx, default),
        weighting,
    )
    return ctx.sql.query(group_sql(ctx, relation, time_col))


def component_ports(ctx: Computation, c: str) -> list[int]:
    found = ctx.sql.query(
        f"SELECT DISTINCT port_index FROM {ctx.ports} "  # noqa: S608
        f"WHERE component = {lit(c)} ORDER BY port_index"
    )
    return [int(p) for p in found["port_index"]]


def dispatch_variable(c: str, port: int) -> str:
    """The output attribute holding component `c`'s dispatch at `port`."""
    return "p" if c in ONE_PORT_COMPONENTS else f"p{port}"


def dispatch(
    ctx: Computation,
    c: str,
    variable: str,
    expression: str,
    port: int | None,
    joins: str = "",
) -> str:
    """Per-snapshot rows of `variable` for `c`'s port rows, `expression` of `o.value`.

    `expression` may read the port's `sign` as `p.sign`, and whatever the extra
    `joins` (placed after the output join, over `p` and `o`) bring in. A branch
    port's row also matches on the bus it sits at, which tells it from a
    same-named asset of another branch type in the shared `output_p<port>` view.
    """
    out = ctx.sql.output(variable)
    stochastic = ctx.sql.meta.stochastic
    on_port = "" if port is None else f" AND p.port_index = {port}"
    on_bus = " AND o.bus = p.bus" if c in BRANCH_COMPONENTS and port is not None else ""
    return (
        "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
        "o.period AS period, p.pid AS pid, p.bid AS bid, p.name AS name, "
        "p.bus AS bus, p.bus_carrier AS bus_carrier, p.carrier AS carrier, "
        f"o.snapshot AS snapshot, {expression} AS value "
        f'FROM {ctx.ports} p JOIN "{out}" o ON o.name = p.name '
        f"AND {in_scenario('o.scenario', 'p.scenario', stochastic=stochastic)}"
        f"{on_bus}{joins} "
        f"WHERE p.component = {lit(c)}{on_port}"
    )


# -- energy balance, supply, withdrawal --------------------------------------


def energy_balance(ctx: Computation) -> pd.DataFrame:
    """`sign * p<port>` per asset port, clipped by the query's direction."""
    return _balance(ctx, ctx.query.direction or "both")


def supply(ctx: Computation) -> pd.DataFrame:
    """The positive part of the energy balance."""
    return _balance(ctx, "supply")


def withdrawal(ctx: Computation) -> pd.DataFrame:
    """The negative part of the energy balance, as a positive magnitude."""
    return _balance(ctx, "withdrawal")


def _balance(ctx: Computation, direction: str) -> pd.DataFrame:
    return grouped(ctx, balance_pieces(ctx, direction), "sum")


def balance_pieces(ctx: Computation, direction: str) -> list[str]:
    """One select per component port: the `direction` clip of `sign * p<port>`."""
    clip = _CLIP[direction]
    pieces = []
    for c in ctx.components:
        for port in component_ports(ctx, c):
            signed = clip.format(x="p.sign * o.value")
            pieces.append(dispatch(ctx, c, dispatch_variable(c, port), signed, port))
    return pieces


def energy_unit(ctx: Computation) -> str | None:
    """The bus carriers' unit when the filter names carriers of one unit."""
    bus_carrier = ctx.query.filters.bus_carrier
    if bus_carrier is None:
        return None
    buses = ctx.sql.query(f"SELECT DISTINCT carrier, unit FROM {ctx.buses}")  # noqa: S608
    carriers = set(buses["carrier"].dropna())
    if isinstance(bus_carrier, str):
        wanted = (
            {bus_carrier}
            if bus_carrier in carriers
            else {c for c in carriers if re.search(bus_carrier, c)}
        )
    else:
        wanted = set(bus_carrier)
    units = set(buses[buses["carrier"].isin(wanted)]["unit"].dropna())
    return units.pop() if len(units) == 1 else None


# -- transmission ------------------------------------------------------------


def transmission(ctx: Computation) -> pd.DataFrame:
    """Raw `p<port>` of the branches that transmit between buses of one carrier."""
    bus_carrier = ctx.query.filters.bus_carrier
    wanted = (
        [None]
        if bus_carrier is None
        else [bus_carrier]
        if isinstance(bus_carrier, str)
        else bus_carrier
    )
    members: set[tuple[str, str]] = set()
    for carrier in wanted:
        found = transmission_branches(ctx.sql, carrier)
        members |= set(zip(found["component"], found["name"], strict=True))
    pieces = []
    for c in ctx.components:
        names = sorted(name for comp, name in members if comp == c)
        if not names:
            continue
        keep = ", ".join(lit(n) for n in names)
        for port in component_ports(ctx, c):
            piece = dispatch(ctx, c, dispatch_variable(c, port), "o.value", port)
            pieces.append(f"{piece} AND p.name IN ({keep})")
    if pieces:
        check_bus_columns(ctx.sql, ctx.groupby)
    return grouped(ctx, pieces, "sum")


# -- curtailment -------------------------------------------------------------


def curtailment(ctx: Computation) -> pd.DataFrame:
    """`clip(p_max_pu * p_nom_opt - p, lower=0)` for assets with a `p_max_pu` series."""
    sql = ctx.sql
    pieces = []
    for c in ctx.components:
        specs = sql.attribute_specs(c)
        if "p_max_pu" not in specs or "p_nom" not in sql.static_columns(c):
            continue
        if _p_unstored(ctx, c):
            continue
        columns = sql.static_columns(c)
        static = (
            "CAST(s.p_max_pu AS DOUBLE)"
            if "p_max_pu" in columns
            else repr(float(specs["p_max_pu"]["default"]))
        )
        limit = sql.attribute("p_max_pu")
        nominal = sql.output("p_nom_opt")
        dispatch = sql.output("p")
        scenario = "p.scenario"
        stochastic = sql.meta.stochastic
        multi_period = sql.meta.multi_period
        mine = names_of(ctx, c)
        # What holds per asset (the static limit, the capacity) joins before the
        # snapshots multiply the rows; only the two series join after.
        pieces.append(
            "SELECT b.component AS component, b.scenario AS scenario, "  # noqa: S608
            "sw.period AS period, b.pid AS pid, b.name AS name, b.bus AS bus, "
            "b.bus_carrier AS bus_carrier, b.carrier AS carrier, "
            "sw.snapshot AS snapshot, "
            "GREATEST(COALESCE(ts.value, b.limit_static) * b.nominal "
            "- COALESCE(po.value, 0.0), 0.0) AS value FROM ("
            "SELECT p.component, p.scenario, p.pid, p.name, p.bus, p.bus_carrier, "
            f"p.carrier, COALESCE(st.value, {static}) AS limit_static, "
            "COALESCE(nom.value, 0.0) AS nominal "
            f'FROM {ctx.ports} p JOIN (SELECT DISTINCT name, scenario FROM "{limit}" '
            "WHERE snapshot IS NOT NULL) a ON a.name = p.name "
            f"AND {in_scenario('a.scenario', scenario, stochastic=stochastic)} "
            f'LEFT JOIN "{limit}" st ON st.name = p.name AND st.snapshot IS NULL '
            f"AND {in_scenario('st.scenario', scenario, stochastic=stochastic)} "
            f'LEFT JOIN "{nominal}" nom ON nom.name = p.name '
            f"AND {in_scenario('nom.scenario', scenario, stochastic=stochastic)} "
            f'LEFT JOIN "{sql.static(c)}" s ON s.name = p.name'
            f"{_static_scenario(sql, c)} "
            f"WHERE p.component = {lit(c)}) b "
            f'CROSS JOIN "{sql.snapshot_weightings}" sw '
            f'LEFT JOIN (SELECT * FROM "{limit}" WHERE name IN {mine}) ts '
            "ON ts.name = b.name AND ts.snapshot = sw.snapshot "
            f"AND {same_key('ts.period', 'sw.period', varies=multi_period)} "
            f"AND {in_scenario('ts.scenario', 'b.scenario', stochastic=stochastic)} "
            f'LEFT JOIN (SELECT * FROM "{dispatch}" WHERE name IN {mine}) po '
            "ON po.name = b.name "
            "AND po.snapshot = sw.snapshot "
            f"AND {same_key('po.period', 'sw.period', varies=multi_period)} "
            f"AND {in_scenario('po.scenario', 'b.scenario', stochastic=stochastic)}"
        )
    return grouped(ctx, pieces, "sum")


def _static_scenario(sql: RecordSQL, c: str) -> str:
    """Restrict the static join to the row's scenario when the type varies by it."""
    if "scenario" in sql.con.table(sql.static(c)).columns:
        return f" AND {in_scenario('s.scenario', 'p.scenario')}"
    return ""


# -- capacity factor ---------------------------------------------------------


def _p_unstored(ctx: Computation, c: str) -> bool:
    """Whether a branch type's `p` was never stored but its `p0` was.

    Such a record comes from a network that only carried `p0` for its links,
    where pypsa's `dynamic.p` is empty: `get_operation` falls back to `p0`, and
    curtailment, which reads `p` directly, gets NaN and counts nothing.
    """
    if c not in BRANCH_COMPONENTS:
        return False
    sql = ctx.sql
    rows = [
        int(
            sql.query(
                f'SELECT count(*) AS n FROM "{sql.output(variable)}" o '  # noqa: S608
                f'JOIN "{sql.static(c)}" s ON s.name = o.name'
            )["n"].iloc[0]
        )
        for variable in ("p", "p0")
    ]
    return rows[0] == 0 and rows[1] > 0


def operation_variable(ctx: Computation, c: str) -> str:
    """pypsa's `get_operation`: the reference dispatch attribute of `c`."""
    if c in {"Line", "Transformer"}:
        return "p0"
    if c == "Store":
        return "e"
    return "p0" if _p_unstored(ctx, c) else "p"


def capacity_factor(ctx: Computation) -> pd.DataFrame:
    """`|operation|` per group over the group's optimal capacity."""
    pieces = []
    for c in ctx.components:
        variable = operation_variable(ctx, c)
        pieces.append(dispatch(ctx, c, variable, "abs(o.value)", None))
    union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
    relation, time_col = _reduced(
        ctx, union if pieces else empty_values(ctx), _time_mode(ctx, "mean")
    )
    operation = group_sql(ctx, relation, time_col)
    keys = dimension_columns(ctx)
    values = capacity.capacity_values(ctx, optimal=True)
    optimal = group_sql(ctx, values)
    magnitude = group_sql(
        ctx,
        f"SELECT * REPLACE (abs(value) AS value) FROM ({values})",  # noqa: S608
    )
    on = ", ".join(keys)
    return ctx.sql.query(
        f"SELECT {', '.join(f'n.{k}' for k in dimension_columns(ctx, time_col))}, "  # noqa: S608
        "n.value / CASE WHEN isfinite(m.value) "
        f"AND abs(d.value) <= {_NOISE} * m.value THEN 0.0 ELSE d.value END AS value "
        f"FROM ({operation}) n JOIN ({optimal}) d USING ({on}) "
        f"JOIN ({magnitude}) m USING ({on}) ORDER BY ALL"
    )
