"""The cost metrics: capex, installed and expanded capex, overnight cost, fom, opex.

Mirrors pypsa's `n.statistics` cost expressions.

Capital cost per unit of capacity is pypsa's `periodized_cost`: where an asset
has an `overnight_cost`, `overnight_cost * annuity(discount_rate, lifetime) *
nyears`, else its `capital_cost`. `nyears` is the period's objective weight sum
over 8760 h, and a record whose periods differ in length cannot carry an
overnight cost (pypsa raises, so does the engine).

- `capex` is `<nom>_opt * (cost + capital_cost_piecewise_opt)`, `installed_capex`
  is `<nom> * cost`, `expanded_capex` their unclipped difference.
- `fom` is `<nom>_opt * fom_cost`, `overnight_cost` is `<nom>_opt * overnight
  cost`, where an asset without a stored overnight cost has it derived from
  `capital_cost / (annuity * nyears)`.
- `opex` sums, per cost type present, the dispatch variable times the
  switchable cost (a series where the record has one, else its static value)
  plus its piecewise output, weighted by the objective snapshot weights. Start-up
  and shut-down costs weigh every snapshot 1 and count committable assets only,
  stand-by costs weigh the commitment status.
- `system_cost` is capex + fom + opex under the same filters.

On a multi-period record every value is multiplied by its period's objective
weight, which pypsa skips for `fom` and `overnight_cost` (registered divergences).
A static metric gets one row per period an asset is active in, as capacity does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.services.statistics.aggregate import (
    dimension_columns,
    empty_values,
    first_buckets,
    group_ports,
    group_sql,
    weight_time_ports,
)
from pypsa_app.backend.services.statistics.assets import (
    in_scenario,
    lit,
    same_key,
    scenario_scope,
)
from pypsa_app.backend.services.statistics.capacity import (
    NOMINAL_ATTRS,
    capacity_components,
    scenario_input,
)
from pypsa_app.backend.services.statistics.query import (
    CostType,
    StatisticsQueryError,
)

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.record import RecordSQL
    from pypsa_app.backend.services.statistics.aggregate import TimeMode, Weighting
    from pypsa_app.backend.services.statistics.assets import Computation
    from pypsa_app.backend.services.statistics.query import StatisticsQuery

__all__ = [
    "capex",
    "cost_unit",
    "expanded_capex",
    "fom",
    "installed_capex",
    "opex",
    "opex_components",
    "overnight_cost",
    "static_cost_components",
    "system_cost",
]

HOURS_PER_YEAR = 8760.0

# The components `opex` counts: those with a dispatch variable in pypsa's
# `variables.csv` carrying a cost.
OPEX_COMPONENTS = ("Generator", "Link", "Process", "Store", "StorageUnit")

# Cost type to the variable it prices, per component. A `{port}` is the port
# index of a Link or Process (`p0`, `p1`, ...). From `pypsa/data/variables.csv`.
_PRICED_VARIABLE: dict[str, dict[str, str]] = {
    "marginal_cost": {
        "Generator": "p",
        "Link": "p{port}",
        "Process": "p{port}",
        "Store": "p",
        "StorageUnit": "p_dispatch",
    },
    "marginal_cost_storage": {"Store": "e", "StorageUnit": "state_of_charge"},
    "marginal_cost_quadratic": {
        "Generator": "p",
        "Link": "p{port}",
        "Process": "p{port}",
        "Store": "p",
        "StorageUnit": "p_dispatch",
    },
    "spill_cost": {"StorageUnit": "spill"},
}

# Committable cost types: the variable they price and its snapshot weight.
_COMMITTABLE_VARIABLE: dict[str, tuple[str, Weighting]] = {
    "start_up_cost": ("start_up", "unit"),
    "shut_down_cost": ("shut_down", "unit"),
    "stand_by_cost": ("status", "objective"),
}

# pypsa's order is irrelevant to the sum; this one is for stable SQL.
_ALL_COST_TYPES: tuple[CostType, ...] = (
    "marginal_cost",
    "marginal_cost_storage",
    "marginal_cost_quadratic",
    "spill_cost",
    "start_up_cost",
    "shut_down_cost",
    "stand_by_cost",
)

Quantity = Literal["capex", "installed", "expanded", "fom", "overnight"]

# The attributes each static quantity reads: `nom` and `opt` are the nominal
# capacity and its optimum, `piece` the piecewise capex output.
_NEEDS: dict[Quantity, tuple[str, ...]] = {
    "capex": ("opt", "capital_cost", "overnight_cost", "discount_rate", "lifetime"),
    "installed": ("nom", "capital_cost", "overnight_cost", "discount_rate", "lifetime"),
    "expanded": (
        "nom",
        "opt",
        "capital_cost",
        "overnight_cost",
        "discount_rate",
        "lifetime",
    ),
    "fom": ("opt", "fom_cost"),
    "overnight": (
        "opt",
        "capital_cost",
        "overnight_cost",
        "discount_rate",
        "lifetime",
    ),
}


def static_cost_components(query: StatisticsQuery) -> tuple[str, ...]:
    """The components the static cost metrics count: those with a nominal capacity."""
    return capacity_components(query)


def opex_components(query: StatisticsQuery) -> tuple[str, ...]:
    """The components `opex` counts."""
    requested = query.filters.components
    return tuple(
        c
        for c in (requested if requested is not None else OPEX_COMPONENTS)
        if c in OPEX_COMPONENTS
    )


def cost_unit(_ctx: Computation) -> str:
    """pypsa labels every cost `currency`."""
    return "currency"


# -- static metrics ----------------------------------------------------------


def capex(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * (cost + piecewise)`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "capex"))


def installed_capex(ctx: Computation) -> pd.DataFrame:
    """`<nom> * cost`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "installed"))


def expanded_capex(ctx: Computation) -> pd.DataFrame:
    """`capex - installed_capex` per group, unclipped.

    Subtracted per asset before grouping, so an unexpanded asset cancels to
    exactly 0 instead of leaving float noise from two independent group sums.
    """
    return group_ports(ctx, _static_values(ctx, "expanded"))


def fom(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * fom_cost`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "fom"))


def overnight_cost(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * overnight cost`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "overnight"))


def _combined(
    ctx: Computation, parts: list[tuple[int, str]], time_col: str | None = None
) -> str:
    """SQL summing grouped frames, each with a sign, a missing key counting 0."""
    keys = ", ".join(dimension_columns(ctx, time_col))
    union = " UNION ALL ".join(
        f"SELECT {keys}, {sign} * value AS value FROM ({part})"  # noqa: S608
        for sign, part in parts
    )
    return (
        f"SELECT {keys}, SUM(value) AS value FROM ({union}) "  # noqa: S608
        "GROUP BY ALL ORDER BY ALL"
    )


def _annuity(rate: str, lifetime: str) -> str:
    """pypsa's `annuity` over SQL columns, `1/L` at r=0 and the limit for infinite L."""
    return (
        f"CASE WHEN isinf({lifetime}) THEN greatest({rate}, 0.0) "
        f"WHEN {rate} = 0 THEN 1.0 / {lifetime} "
        f"ELSE {rate} / (1.0 - pow(1.0 + {rate}, -{lifetime})) END"
    )


def _missing(column: str) -> str:
    return f"({column} IS NULL OR isnan({column}))"


def _period_years(sql: RecordSQL) -> list[float]:
    """Each period's objective weight sum in years (one entry for a single period)."""
    frame = sql.query(
        f"SELECT SUM(objective) AS hours FROM {sql.snapshot_weightings} "  # noqa: S608
        "GROUP BY period ORDER BY period"
    )
    return [float(h) / HOURS_PER_YEAR for h in frame["hours"]]


def _base(ctx: Computation, c: str, quantity: Quantity) -> str | None:
    """Per-asset relation of `c`'s attributes for `quantity`, one row per scenario.

    Columns `name`, `scenario` and the attributes of `_NEEDS`. `None` when the
    type lacks one of them, which pypsa answers with an empty series.
    """
    sql = ctx.sql
    columns = sql.static_columns(c)
    specs = sql.attribute_specs(c)
    scenario, cross = scenario_scope(sql, sql.static(c))
    joins = [cross]
    selected = [f"{scenario} AS scenario"]
    for i, need in enumerate(_NEEDS[quantity]):
        alias = f"a{i}"
        if need in {"nom", "opt"}:
            attr = NOMINAL_ATTRS[c]
            if attr not in columns:
                return None
            if need == "opt":
                joins.append(
                    f'LEFT JOIN "{sql.output(f"{attr}_opt")}" {alias} ON {alias}.name '
                    f"= s.name AND {in_scenario(f'{alias}.scenario', scenario)}"
                )
                selected.append(f"COALESCE({alias}.value, 0.0) AS opt")
            else:
                value, join = scenario_input(sql, attr, scenario, alias)
                joins.append(join)
                selected.append(f"{value} AS nom")
            continue
        if need not in columns and need not in specs:
            return None
        spec = specs.get(need)
        default = None if spec is None else spec["default"]
        static = (
            None
            if need in columns
            else "NULL::DOUBLE"
            if default is None
            else repr(float(default))
        )
        value, join = scenario_input(sql, need, scenario, alias, static=static)
        joins.append(join)
        selected.append(f"{value} AS {need}")
    if quantity in {"capex", "expanded"}:
        joins.append(
            f'LEFT JOIN "{sql.output("capital_cost_piecewise_opt")}" pc ON pc.name = '
            f"s.name AND {in_scenario('pc.scenario', scenario)}"
        )
        selected.append("COALESCE(pc.value, 0.0) AS piece")
    return (
        f"SELECT s.name AS name, {', '.join(selected)} "  # noqa: S608
        f'FROM "{sql.static(c)}" s {" ".join(joins)}'
    )


def _check_periods(ctx: Computation, c: str, base: str, years: list[float]) -> None:
    """Refuse an overnight cost where the periods differ in length, as pypsa does."""
    if len(set(years)) <= 1:
        return
    found = ctx.sql.query(
        f"SELECT count(*) AS n FROM ({base}) WHERE NOT {_missing('overnight_cost')}"  # noqa: S608
    )
    if int(found["n"].iloc[0]):
        msg = (
            f"{c}: overnight_cost cannot be used when the investment periods "
            "have different durations, give capital_cost instead or use "
            "periods of equal duration"
        )
        raise StatisticsQueryError(msg)


def _check_derivable(ctx: Computation, c: str, base: str) -> None:
    """Refuse a capital cost that has no discount rate or lifetime to derive from."""
    bad = ctx.sql.query(
        f"SELECT DISTINCT name FROM ({base}) "  # noqa: S608
        f"WHERE {_missing('overnight_cost')} AND capital_cost != 0 "
        f"AND ({_missing('discount_rate')} OR {_missing('lifetime')}) ORDER BY name"
    )
    if len(bad):
        names = ", ".join(bad["name"].head(5))
        msg = (
            f"{c}: cannot derive overnight_cost for {names}, which have a "
            "capital_cost but no overnight_cost, and so need a discount_rate "
            "and a lifetime"
        )
        raise StatisticsQueryError(msg)


def _static_values(ctx: Computation, quantity: Quantity) -> str:
    """Per-port values of a static `quantity`: `PORT_COLUMNS` and `value`."""
    sql = ctx.sql
    years = _period_years(sql)
    nyears = years[0] if years else 1.0
    mean_years = sum(years) / len(years) if years else 1.0
    parts = []
    for c in ctx.components:
        base = _base(ctx, c, quantity)
        if base is None:
            continue
        if quantity in {"capex", "installed", "expanded"}:
            _check_periods(ctx, c, base, years)
        if quantity == "overnight":
            _check_derivable(ctx, c, base)
        parts.append(
            f"SELECT {lit(c)} AS component, name, scenario, "  # noqa: S608
            f"{_quantity_sql(quantity, nyears, mean_years)} AS v FROM ({base})"
        )
    if not parts:
        parts.append(
            "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS name, "
            "NULL::VARCHAR AS scenario, NULL::DOUBLE AS v WHERE FALSE"
        )
    if sql.meta.multi_period:
        period = "pw.period"
        weight = " * pw.objective"
        expand = (
            f'JOIN "{sql.period_weightings}" pw '
            "ON pw.period >= p.build_year AND pw.period < p.build_year + p.lifetime"
        )
    else:
        period, weight, expand = "NULL::BIGINT", "", ""
    return (
        "SELECT p.component, p.scenario, "  # noqa: S608
        f"{period} AS period, p.name, p.bus, p.bus_carrier, p.carrier, "
        f"n.v{weight} AS value "
        f"FROM {ctx.ports} p JOIN ({' UNION ALL '.join(parts)}) n "
        "ON n.component = p.component AND n.name = p.name "
        f"AND n.scenario IS NOT DISTINCT FROM p.scenario {expand}"
    )


def _quantity_sql(quantity: Quantity, nyears: float, mean_years: float) -> str:
    """The per-asset SQL of `quantity` over the columns of `_base`."""
    annual = (
        f"CASE WHEN {_missing('overnight_cost')} THEN capital_cost "
        f"ELSE overnight_cost * {_annuity('discount_rate', 'lifetime')} "
        f"* {nyears!r} END"
    )
    match quantity:
        case "capex":
            return f"opt * ({annual} + piece)"
        case "installed":
            return f"nom * ({annual})"
        case "expanded":
            return f"opt * ({annual} + piece) - nom * ({annual})"
        case "fom":
            return "opt * fom_cost"
        case "overnight":
            # A zero annuity divides to inf, as pypsa's capital/0 does.
            derived = (
                f"capital_cost / ({_annuity('discount_rate', 'lifetime')} "
                f"* {mean_years!r})"
            )
            return (
                f"opt * CASE WHEN {_missing('overnight_cost')} "
                f"THEN {derived} ELSE overnight_cost END"
            )


# -- opex --------------------------------------------------------------------


def opex(ctx: Computation) -> pd.DataFrame:
    """Dispatch times switchable cost per cost type, period-weighted."""
    return group_ports(ctx, *_opex_values(ctx, _opex_mode(ctx)))


def _opex_mode(ctx: Computation) -> TimeMode:
    return ctx.query.groupby_time or "sum"


def _opex_values(ctx: Computation, mode: TimeMode) -> tuple[str, str | None]:
    """The opex relation and its time column, ready for `group_sql`."""
    query = ctx.query
    wanted = query.cost_types if query.cost_types is not None else _ALL_COST_TYPES
    terms: list[tuple[str, Weighting]] = []
    for c in ctx.components:
        if c not in OPEX_COMPONENTS:
            continue
        for cost_type in _ALL_COST_TYPES:
            if cost_type in wanted:
                terms.extend(_terms(ctx, c, cost_type))
    reduced: list[str] = []
    time_col: str | None = None
    for relation, weighting in terms or [(empty_values(ctx), "objective")]:
        weighted, time_col = weight_time_ports(
            ctx,
            relation,
            weighting=weighting,
            mode=mode,
            step=query.step,
            window=query.window,
        )
        reduced.append(weighted)
    union = " UNION ALL ".join(f"SELECT * FROM ({r})" for r in reduced)  # noqa: S608
    if ctx.sql.meta.multi_period:
        union = (
            f"SELECT v.* REPLACE (v.value * pwt.objective AS value) FROM ({union}) v "  # noqa: S608
            f'JOIN "{ctx.sql.period_weightings}" pwt ON pwt.period = v.period'
        )
    return union, time_col


def _terms(
    ctx: Computation, c: str, cost_type: CostType
) -> list[tuple[str, Weighting]]:
    """The (values relation, weighting) terms of `cost_type` on component `c`."""
    sql = ctx.sql
    columns = sql.static_columns(c)
    specs = sql.attribute_specs(c)
    if cost_type not in columns and cost_type not in specs:
        return []
    squared = cost_type == "marginal_cost_quadratic"
    weighting: Weighting = "objective"
    committable = False
    if cost_type in _COMMITTABLE_VARIABLE:
        variable, weighting = _COMMITTABLE_VARIABLE[cost_type]
        committable = True
        if "committable" not in columns:
            return []
    else:
        variable = _PRICED_VARIABLE[cost_type].get(c, "")
        if not variable:
            return []
    spec = specs.get(cost_type)
    default = None if spec is None else spec["default"]
    static = (
        f"CAST(s.{cost_type} AS DOUBLE)"
        if cost_type in columns
        else "0.0"
        if default is None
        else repr(float(default))
    )
    ports = (
        ctx.sql.query(
            f"SELECT DISTINCT port_index FROM {ctx.ports} "  # noqa: S608
            f"WHERE component = {lit(c)} ORDER BY port_index"
        )["port_index"].tolist()
        if "{port}" in variable
        else [0]
    )
    return [
        (
            _term(
                ctx,
                c,
                cost_type,
                variable.format(port=port),
                port,
                static,
                squared=squared,
                committable=committable,
            ),
            weighting,
        )
        for port in ports
    ]


def _term(  # noqa: PLR0913 - one SQL builder, the arguments are its parts
    ctx: Computation,
    c: str,
    cost_type: str,
    variable: str,
    port: int,
    static: str,
    *,
    squared: bool,
    committable: bool,
) -> str:
    sql = ctx.sql
    cost = sql.attribute(cost_type)
    piece = sql.output(f"{cost_type}_piecewise_opt")
    out = sql.output(variable)
    scenario = "p.scenario"
    stochastic = sql.meta.stochastic
    power = "o.value * o.value" if squared else "o.value"
    only = ""
    if committable:
        only = (
            " AND p.name IN (SELECT name FROM "  # noqa: S608
            f'"{sql.static(c)}" WHERE committable)'
        )
    multi_period = sql.meta.multi_period
    # What holds per asset (the static cost) joins before the series multiply
    # the rows; only the two cost series join after.
    return (
        "SELECT b.pid AS pid, o.period AS period, o.snapshot AS snapshot, "  # noqa: S608
        f"{power} * (COALESCE(ts.value, b.cost_static) "
        "+ COALESCE(pc.value, 0.0)) AS value FROM ("
        "SELECT p.pid, p.name, p.scenario, "
        f"COALESCE(st.value, {static}) AS cost_static "
        f'FROM {ctx.ports} p LEFT JOIN "{cost}" st ON st.name = p.name '
        f"AND st.snapshot IS NULL "
        f"AND {in_scenario('st.scenario', scenario, stochastic=stochastic)} "
        f'LEFT JOIN "{sql.static(c)}" s ON s.name = p.name '
        f"WHERE p.component = {lit(c)} AND p.port_index = {port}{only}) b "
        f'JOIN "{out}" o ON o.name = b.name '
        f"AND {in_scenario('o.scenario', 'b.scenario', stochastic=stochastic)} "
        f'LEFT JOIN "{cost}" ts ON ts.name = o.name AND ts.snapshot = o.snapshot '
        f"AND {same_key('ts.period', 'o.period', varies=multi_period)} "
        f"AND {in_scenario('ts.scenario', 'b.scenario', stochastic=stochastic)} "
        f'LEFT JOIN "{piece}" pc ON pc.name = o.name AND pc.snapshot = o.snapshot '
        f"AND {same_key('pc.period', 'o.period', varies=multi_period)} "
        f"AND {in_scenario('pc.scenario', 'b.scenario', stochastic=stochastic)}"
    )


# -- system cost -------------------------------------------------------------


def system_cost(ctx: Computation) -> pd.DataFrame:
    """capex + fom + opex, a group missing from one part counting 0.

    pypsa's `system_cost` passes `groupby_time` to `opex` alone and treats
    `False` as `"sum"` (deprecated), so `none` means `sum` here.
    """
    mode: TimeMode = "sum" if _opex_mode(ctx) == "none" else _opex_mode(ctx)
    values, time_col = _opex_values(ctx, mode)
    capex = group_sql(ctx, _static_values(ctx, "capex"))
    fom = group_sql(ctx, _static_values(ctx, "fom"))
    window = ctx.query.window
    if time_col is not None or (
        window is not None and (window.start is not None or window.end is not None)
    ):
        capex, fom = (
            _in_windowed_periods(ctx, part, time_col) for part in (capex, fom)
        )
    return ctx.sql.query(
        _combined(
            ctx,
            [(1, capex), (1, fom), (1, group_sql(ctx, values, time_col))],
            time_col,
        )
    )


def _in_windowed_periods(ctx: Computation, grouped: str, time_col: str | None) -> str:
    """A static cost frame kept for the periods the window intersects.

    A window filters time, and capex and fom are per-period statics: a period
    the window touches keeps its full cost, one it misses drops it, with or
    without a step. With a step the cost also lands in the period's first
    bucket.
    """
    query = ctx.query
    firsts = first_buckets(ctx, query.step, query.window)
    on = same_key("f.period", "g.period", varies=ctx.sql.meta.multi_period)
    columns = "g.*, f.step" if time_col is not None else "g.*"
    return f"SELECT {columns} FROM ({grouped}) g JOIN ({firsts}) f ON {on}"  # noqa: S608
