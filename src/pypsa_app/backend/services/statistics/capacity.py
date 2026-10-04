"""Installed, optimal and expanded capacity.

Mirrors pypsa's `n.statistics.{installed,optimal,expanded}_capacity`. The value
of a port is the nominal capacity (`p_nom`, `s_nom` or `e_nom`, or its `_opt`
solution) times the port's efficiency, so a conversion link counts what it
delivers at each port. It is made absolute only when the query resolves to the
first port alone. A multi-period record gets one row per investment period an
asset is active in. `storage=True` narrows to Store and StorageUnit and counts
a StorageUnit in MWh through `max_hours`. A nominal capacity or `max_hours`
that differs between scenarios is read per scenario from the record's long
input view.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.statistics.aggregate import (
    dimension_columns,
    group_ports,
    group_sql,
)
from pypsa_app.backend.services.statistics.assets import (
    in_scenario,
    lit,
    scenario_scope,
)

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.record import RecordSQL
    from pypsa_app.backend.services.statistics.assets import Computation
    from pypsa_app.backend.services.statistics.query import StatisticsQuery

__all__ = [
    "NOMINAL_ATTRS",
    "capacity_components",
    "capacity_unit",
    "capacity_values",
    "expanded_capacity",
    "installed_capacity",
    "optimal_capacity",
    "scenario_input",
]

# pypsa's `nominal_attrs`: the capacity attribute of each component that has one.
NOMINAL_ATTRS = {
    "Generator": "p_nom",
    "Line": "s_nom",
    "Link": "p_nom",
    "Process": "p_nom",
    "StorageUnit": "p_nom",
    "Store": "e_nom",
    "Transformer": "s_nom",
}

_STORAGE_COMPONENTS = ("Store", "StorageUnit")


def capacity_components(query: StatisticsQuery) -> tuple[str, ...]:
    """The components a capacity query counts.

    `storage=True` replaces any requested components, as in pypsa. A type
    without a nominal capacity has nothing to count.
    """
    if query.storage:
        return _STORAGE_COMPONENTS
    requested = query.filters.components
    return tuple(
        c
        for c in (requested if requested is not None else NOMINAL_ATTRS)
        if c in NOMINAL_ATTRS
    )


def capacity_unit(ctx: Computation) -> str:
    """`MW`, or `MWh` when counting storage energy."""
    return "MWh" if ctx.query.storage else "MW"


def installed_capacity(ctx: Computation) -> pd.DataFrame:
    """Nominal capacity times port efficiency, grouped."""
    return group_ports(ctx, capacity_values(ctx, optimal=False))


def optimal_capacity(ctx: Computation) -> pd.DataFrame:
    """Optimised nominal capacity times port efficiency, grouped."""
    return group_ports(ctx, capacity_values(ctx, optimal=True))


def expanded_capacity(ctx: Computation) -> pd.DataFrame:
    """`optimal - installed` per group where `|optimal| > |installed|`, else 0."""
    keys = dimension_columns(ctx)
    optimal = group_sql(ctx, capacity_values(ctx, optimal=True))
    installed = group_sql(ctx, capacity_values(ctx, optimal=False))
    on = ", ".join(keys)
    return ctx.sql.query(
        f"SELECT {', '.join(f'o.{k}' for k in keys)}, "  # noqa: S608
        "CASE WHEN abs(o.value) > abs(COALESCE(i.value, 0.0)) "
        "THEN o.value - COALESCE(i.value, 0.0) ELSE 0.0 END AS value "
        f"FROM ({optimal}) o LEFT JOIN ({installed}) i USING ({on}) "
        "ORDER BY ALL"
    )


def scenario_input(
    sql: RecordSQL,
    attr: str,
    scenario: str,
    alias: str,
    *,
    static: str | None = None,
) -> tuple[str, str]:
    """(value expression, join) reading `attr` for each row's scenario.

    A record moves an attribute that differs between scenarios out of the
    static frame, which keeps only its default, into the long `input_<attr>`
    view. The long row of the row's scenario wins, the static cell is the
    fallback: `s.<attr>`, or the `static` expression when the type's static
    frame has no such column.
    """
    view = sql.attribute(attr)
    join = (
        f'LEFT JOIN "{view}" {alias} ON {alias}.name = s.name '
        f"AND {alias}.snapshot IS NULL AND {in_scenario(f'{alias}.scenario', scenario)}"
    )
    fallback = f"CAST(s.{attr} AS DOUBLE)" if static is None else static
    return f"COALESCE({alias}.value, {fallback})", join


def capacity_values(ctx: Computation, *, optimal: bool) -> str:
    """Per-port capacity values as a relation of `PORT_COLUMNS` and `value`."""
    sql = ctx.sql
    storage = ctx.query.storage
    nominal = []
    for c in ctx.components:
        attr = NOMINAL_ATTRS[c]
        columns = sql.static_columns(c)
        if attr not in columns:
            continue
        scenario, cross = scenario_scope(sql, sql.static(c))
        joins = [cross]
        hours = "1.0"
        if storage and c == "StorageUnit" and "max_hours" in columns:
            hours, join = scenario_input(sql, "max_hours", scenario, "h")
            joins.append(join)
        if optimal:
            solution = sql.output(f"{attr}_opt")
            joins.append(
                f'LEFT JOIN "{solution}" o '
                f"ON o.name = s.name AND {in_scenario('o.scenario', scenario)}"
            )
            value = "COALESCE(o.value, 0.0)"
        else:
            value, join = scenario_input(sql, attr, scenario, "v")
            joins.append(join)
        nominal.append(
            f"SELECT {lit(c)} AS component, s.name AS name, {scenario} AS scenario, "  # noqa: S608
            f"{value} * {hours} AS nom "
            f'FROM "{sql.static(c)}" s {" ".join(joins)}'
        )
    if not nominal:
        nominal.append(
            "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS name, "
            "NULL::VARCHAR AS scenario, NULL::DOUBLE AS nom WHERE FALSE"
        )
    efficiency = "p.efficiency"
    if ctx.single_port:
        absolute = ", ".join(lit(c) for c in sorted(ctx.single_port))
        efficiency = (
            f"CASE WHEN p.component IN ({absolute}) THEN abs(p.efficiency) "
            "ELSE p.efficiency END"
        )
    if sql.meta.multi_period:
        period = "pw.period"
        expand = (
            f'JOIN "{sql.period_weightings}" pw '
            "ON pw.period >= p.build_year AND pw.period < p.build_year + p.lifetime"
        )
    else:
        period = "NULL::BIGINT"
        expand = ""
    return (
        "SELECT p.component, p.scenario, "  # noqa: S608
        f"{period} AS period, p.name, p.bus, p.bus_carrier, p.carrier, "
        f"n.nom * {efficiency} AS value "
        f"FROM {ctx.ports} p JOIN ({' UNION ALL '.join(nominal)}) n "
        "ON n.component = p.component AND n.name = p.name "
        f"AND n.scenario IS NOT DISTINCT FROM p.scenario {expand}"
    )
