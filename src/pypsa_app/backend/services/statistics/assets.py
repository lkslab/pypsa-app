"""The asset-port layer: one row per (component, scenario, name, port).

`prepare` builds the `stat_ports` view on a record's DuckDB connection for one
query. Every statistic starts from these rows, so the filters pypsa applies
before it computes (the active-asset mask, `at_port`, `bus_carrier`, `carrier`)
live here once, and a metric only adds the values it multiplies in.

`stat_ports` columns:

- `pid`, a number unique to the row, which a metric carries through its joins
  and group-bys in place of the string columns it stands for
- `component`, `scenario` (NULL on a deterministic record), `name`
- `port_index` (0 for a one-port) and `port` (its label, `""` for a one-port)
- `bus` (`""` for a link's unused port), its `bid`, and `bus_carrier` (NULL there, so a
  `bus_carrier` filter never matches it), and the asset's own `carrier` (`""`
  when the type has none)
- `active`, `build_year`, `lifetime` (as stored, `0` and infinity when absent)
- `efficiency`, pypsa's static `port_efficiency`. The record keeps no static
  value for an attribute that also has a series, nor for an unused port, so
  those read as the attribute default
- `sign`, the energy sign: -1 for every branch, else the static `sign`

`stat_buses` is the buses' static view with one row per name, for the groupers
that read through the bus. Its `bid` numbers the buses, and a port carries its
bus's `bid` (NULL for an unused port) so a join on the bus hashes an integer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pandas as pd

from pypsa_app.backend.services.record import RecordError, RecordSQL
from pypsa_app.backend.services.statistics.groupers import GROUPERS
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "BRANCH_COMPONENTS",
    "ONE_PORT_COMPONENTS",
    "STAT_PORTS_ANY",
    "Computation",
    "check_bus_columns",
    "lit",
    "names_of",
    "prepare",
    "same_key",
    "scenario_scope",
    "transmission_branches",
]

BRANCH_COMPONENTS = frozenset({"Line", "Link", "Process", "Transformer"})
ONE_PORT_COMPONENTS = frozenset(
    {"Generator", "Load", "ShuntImpedance", "StorageUnit", "Store"}
)

# Types whose ports are optional: a link has as many as its widest member and
# leaves the rest of its own empty.
SPARSE_PORT_COMPONENTS = frozenset({"Link", "Process"})

STAT_PORTS = "stat_ports"
# `stat_ports` before the active-asset mask and the carrier filter: pypsa's
# withdrawal frame lists a bus that only inactive assets sit on.
STAT_PORTS_ANY = "stat_ports_any"
STAT_BUSES = "stat_buses"
_INF = "CAST('Infinity' AS DOUBLE)"


def lit(value: str) -> str:
    """`value` as a SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def scenario_scope(sql: RecordSQL, view: str, alias: str = "s") -> tuple[str, str]:
    """The scenario of `view`'s rows, as (expression, join to put after the view).

    A record files a type once, without a `scenario` column, when nothing in
    its static frame differs between scenarios. Those rows then belong to every
    scenario, so they are crossed with the scenario list.
    """
    if not sql.meta.stochastic:
        return "NULL::VARCHAR", ""
    if "scenario" in sql.con.table(view).columns:
        return f"{alias}.scenario", ""
    return "sc.scenario", f'CROSS JOIN "{sql.scenario_weightings}" sc'


def in_scenario(column: str, scenario: str, *, stochastic: bool = True) -> str:
    """`column` holds the value of `scenario`, or holds one shared by every scenario.

    Without scenarios every scenario cell is NULL and the test always holds, so a
    deterministic record gets `TRUE`. That matters on a join over a time series:
    DuckDB cannot hash an outer join whose condition mixes both sides in an `OR`
    and falls back to a nested loop, minutes over a full-year record.
    """
    if not stochastic:
        return "TRUE"
    return f"({column} IS NULL OR {column} IS NOT DISTINCT FROM {scenario})"


def names_of(ctx: Computation, c: str) -> str:
    """A subquery of the names of `c`'s ports, to restrict a series `c` joins to.

    DuckDB cannot filter the scan of a series that sits under a left join by
    the keys of the other side, so every one of the record's assets is read;
    this puts the restriction on the scan itself.
    """
    return f"(SELECT name FROM {ctx.ports} WHERE component = {lit(c)})"  # noqa: S608


def same_key(left: str, right: str, *, varies: bool) -> str:
    """`left` and `right` are the same key, a constant `TRUE` where it never varies.

    A period or scenario column that is NULL throughout makes the test always
    hold; stating it as `TRUE` leaves the join one column fewer to hash.
    """
    return f"{left} IS NOT DISTINCT FROM {right}" if varies else "TRUE"


@dataclass(frozen=True)
class Computation:
    """One record's query, ready for a metric to compute over.

    `groupby` is the resolved grouper tuple, `None` for `groupby=False`.
    `single_port` holds the components whose `at_port` resolved to exactly
    port 0, where pypsa makes capacities absolute.
    """

    sql: RecordSQL
    query: StatisticsQuery
    components: tuple[str, ...]
    groupby: tuple[str, ...] | None
    single_port: frozenset[str]

    @property
    def ports(self) -> str:
        """The `stat_ports` view name."""
        return STAT_PORTS

    @property
    def buses(self) -> str:
        """The `stat_buses` view name."""
        return STAT_BUSES


def prepare(
    sql: RecordSQL,
    query: StatisticsQuery,
    components: Sequence[str],
    default_groupby: tuple[str, ...] | None,
    *,
    check_groupby: bool = True,
) -> Computation:
    """Build `stat_ports` on `sql`'s connection and return the query's context.

    A grouper over a Bus column the record lacks is refused here unless
    `check_groupby` is off, for a metric that refuses it itself once it has
    rows to group (pypsa never reaches the grouper of an empty answer).
    """
    present = tuple(
        c
        for c in sorted(set(components))
        if c in sql.connections and c in sql.components
    )
    groupby = _resolve_groupby(query, default_groupby)
    if check_groupby:
        check_bus_columns(sql, groupby)
    _create_buses(sql)

    filters = query.filters
    at_port = filters.at_port
    if at_port is None:
        at_port = "all" if filters.bus_carrier else [0]
    requested = {c: _port_list(sql, c, at_port) for c in present}
    single = frozenset(c for c, p in requested.items() if p == [0])
    ports = {c: _existing(sql, c, p) for c, p in requested.items()}

    parts: list[str] = []
    for c in present:
        parts.extend(_component_parts(sql, c, ports[c]))
    if not parts:
        parts = [_empty_ports()]
    base = " UNION ALL ".join(parts)

    bus_filter = _bus_carrier_filter(sql, filters.bus_carrier)
    carrier_filter = _carrier_filter(sql, filters.carrier, present)
    sql.query(
        f"CREATE OR REPLACE VIEW {STAT_PORTS_ANY} AS "  # noqa: S608
        f"SELECT * FROM ({base}) WHERE {bus_filter}"
    )
    final = f"SELECT * FROM ({base}) WHERE active AND {bus_filter}"  # noqa: S608
    if carrier_filter is not None:
        final = (
            f"SELECT * EXCLUDE (_hit) FROM (SELECT *, {carrier_filter[0]} AS _hit "  # noqa: S608
            f"FROM ({final})) WHERE {carrier_filter[1]}"
        )
    sql.query(
        f"CREATE OR REPLACE VIEW {STAT_PORTS} AS "  # noqa: S608
        "SELECT * FROM (SELECT (row_number() OVER (ORDER BY component, scenario, "
        f"name, port_index))::BIGINT AS pid, * FROM ({final})) ORDER BY pid"
    )
    return Computation(sql, query, present, groupby, single)


def transmission_branches(sql: RecordSQL, bus_carrier: str | None) -> pd.DataFrame:
    """Branches with at least two ports on one bus carrier, exact strings.

    Columns `component`, `name`, `carrier`, `bus_carrier`: one row per
    branch and carrier it transmits. `bus_carrier=None` considers every bus
    carrier, as pypsa's `get_transmission_branches` does.
    """
    _create_buses(sql)
    frames: list[pd.DataFrame] = []
    for c in sorted(BRANCH_COMPONENTS & sql.connections & sql.components):
        carrier = "s.carrier" if "carrier" in sql.static_columns(c) else "''"
        where = "" if bus_carrier is None else f"WHERE bb.carrier = {lit(bus_carrier)}"
        frames.append(
            sql.query(
                f"SELECT {lit(c)} AS component, s.name AS name, {carrier} AS carrier, "  # noqa: S608
                "bb.carrier AS bus_carrier "
                f'FROM "{sql.static(c)}" s '
                f'JOIN "{sql.connections_of(c)}" c ON c.name = s.name '
                f"JOIN {STAT_BUSES} bb ON bb.name = c.bus {where} "
                "GROUP BY ALL HAVING count(*) > 1 "
                "ORDER BY component, name, bus_carrier"
            )
        )
    if not frames:
        return pd.DataFrame(columns=["component", "name", "carrier", "bus_carrier"])
    return pd.concat(frames, ignore_index=True)


# -- groupby -----------------------------------------------------------------


def _resolve_groupby(
    query: StatisticsQuery, default: tuple[str, ...] | None
) -> tuple[str, ...] | None:
    if query.groupby is False:
        return None
    if query.groupby is None:
        return default
    return tuple(query.groupby)


def check_bus_columns(sql: RecordSQL, groupby: tuple[str, ...] | None) -> None:
    columns = sql.static_columns("Bus")
    for name in groupby or ():
        needed = GROUPERS[name].bus_column
        if needed is not None and needed not in columns:
            msg = f"groupby: the network's buses carry no {needed!r} column"
            raise StatisticsQueryError(msg)


# -- ports -------------------------------------------------------------------


def _port_count(sql: RecordSQL, component: str) -> int:
    if component in ONE_PORT_COMPONENTS:
        return 1
    row = sql.query(
        f'SELECT max(order_key) AS k FROM "{sql.connections_of(component)}"'  # noqa: S608
    )
    top = row["k"].iloc[0]
    return 0 if pd.isna(top) else int(top) + 1


def _port_list(
    sql: RecordSQL, component: str, at_port: int | list[int] | Literal["all"]
) -> list[int]:
    """The port indices pypsa's `_as_ports` resolves `at_port` to for `component`."""
    if at_port == "all":
        return list(range(_port_count(sql, component)))
    if isinstance(at_port, int):
        return [at_port]
    return list(at_port)


def _existing(sql: RecordSQL, component: str, ports: list[int]) -> list[int]:
    """`ports` the component type has, as pypsa skips the others (`IndexError`)."""
    count = _port_count(sql, component)
    return [p for p in ports if p < count]


def _empty_ports() -> str:
    return (
        "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS scenario, "
        "NULL::VARCHAR AS name, NULL::BIGINT AS port_index, NULL::VARCHAR AS port, "
        "NULL::VARCHAR AS bus, NULL::VARCHAR AS bus_carrier, NULL::BIGINT AS bid, "
        "NULL::VARCHAR AS carrier, NULL::BOOLEAN AS active, "
        "NULL::BIGINT AS build_year, NULL::DOUBLE AS lifetime, "
        "NULL::DOUBLE AS efficiency, NULL::DOUBLE AS sign WHERE FALSE"
    )


def _component_parts(sql: RecordSQL, c: str, ports: list[int]) -> list[str]:
    """The selects giving `c`'s asset-port rows for the ports in `ports`."""
    if not ports or (c in ONE_PORT_COMPONENTS and 0 not in ports):
        return []
    columns = sql.static_columns(c)
    static = sql.static(c)
    conn = sql.connections_of(c)
    scenario, cross = scenario_scope(sql, static)
    carrier = "s.carrier" if "carrier" in columns else "''"
    active = _active_expr(sql, columns)
    build_year = "CAST(s.build_year AS BIGINT)" if "build_year" in columns else "0"
    lifetime = "CAST(s.lifetime AS DOUBLE)" if "lifetime" in columns else f"{_INF}"
    branch = c in BRANCH_COMPONENTS
    sign = (
        "-1.0" if branch else ("CAST(s.sign AS DOUBLE)" if "sign" in columns else "1.0")
    )
    label = "''" if not branch else "CAST(k.order_key AS VARCHAR)"
    # A link's unused ports (empty bus) hold no connection row, yet pypsa
    # counts them: a row with an empty bus and no bus carrier, so only a
    # `bus_carrier` filter, which an empty port never matches, drops it.
    sparse = c in SPARSE_PORT_COMPONENTS

    parts = []
    for efficiency, join, order_keys in _efficiency_parts(sql, c, ports, scenario):
        keys = ", ".join(f"({k})" for k in order_keys)
        if sparse:
            ends = (
                f"CROSS JOIN (VALUES {keys}) k(order_key) "
                f'LEFT JOIN "{conn}" c ON c.name = s.name AND c.order_key = k.order_key'
            )
            bus = "COALESCE(c.bus, '')"
        else:
            ends = (
                f'JOIN "{conn}" c ON c.name = s.name '
                f"JOIN (VALUES {keys}) k(order_key) ON k.order_key = c.order_key"
            )
            bus = "c.bus"
        parts.append(
            f"SELECT {lit(c)} AS component, {scenario} AS scenario, s.name AS name, "  # noqa: S608
            f"k.order_key::BIGINT AS port_index, {label} AS port, {bus} AS bus, "
            f"bb.carrier AS bus_carrier, bb.bid AS bid, {carrier} AS carrier, "
            f"{active} AS active, {build_year} AS build_year, {lifetime} AS lifetime, "
            f"{efficiency} AS efficiency, {sign} AS sign "
            f'FROM "{static}" s {cross} {ends} '
            f"LEFT JOIN {STAT_BUSES} bb ON bb.name = {bus} {join}"
        )
    return parts


def _active_expr(sql: RecordSQL, columns: dict[str, str]) -> str:
    """pypsa's active-asset mask: `active`, and some period's window if multi-period."""
    active = "s.active" if "active" in columns else "TRUE"
    meta = sql.meta
    if not meta.multi_period or not {"build_year", "lifetime"} <= columns.keys():
        return active
    windows = " OR ".join(
        f"(s.build_year <= {p.period} AND {p.period} < s.build_year + s.lifetime)"
        for p in meta.periods
    )
    return f"({active} AND ({windows or 'FALSE'}))"


def _efficiency_parts(
    sql: RecordSQL, c: str, ports: list[int], scenario: str
) -> list[tuple[str, str, list[int]]]:
    """(efficiency expression, extra join, order keys it covers) for `c`'s ports."""
    if c in ONE_PORT_COMPONENTS:
        return [("1.0", "", [0])]
    if c not in {"Link", "Process"}:
        return [("CASE WHEN c.order_key = 0 THEN -1.0 ELSE 1.0 END", "", ports)]
    specs = sql.attribute_specs(c)
    parts: list[tuple[str, str, list[int]]] = []
    for port in ports:
        if c == "Link" and port == 0:
            parts.append(("-1.0", "", [0]))
            continue
        attr = _coefficient(c, port)
        spec = specs.get(attr)
        default = None if spec is None else spec["default"]
        fallback = "1.0" if default is None else repr(float(default))
        view = sql.attribute(attr)
        join = (
            f'LEFT JOIN "{view}" e ON e.name = s.name AND e.bus = c.bus '
            f"AND e.snapshot IS NULL AND {in_scenario('e.scenario', scenario)}"
        )
        parts.append((f"COALESCE(e.value, {fallback})", join, [port]))
    return parts


def _coefficient(c: str, port: int) -> str:
    """pypsa's `_port_coefficient_attr`: `efficiency`, `efficiency2`, `rate0`, ..."""
    if c == "Link":
        return "efficiency" if port == 1 else f"efficiency{port}"
    return f"rate{port}"


# -- filters -----------------------------------------------------------------


def _create_buses(sql: RecordSQL) -> None:
    """`stat_buses`: the buses' static columns, one row per name, numbered `bid`."""
    columns = sql.static_columns("Bus")
    selected = ", ".join(
        f"{col} AS {col}" if col in columns else f"NULL::VARCHAR AS {col}"
        for col in ("carrier", "country", "location", "unit")
    )
    view = sql.static("Bus")
    shared = "scenario" not in sql.con.table(view).columns
    order = "name" if shared else "name, scenario"
    sql.query(
        f"CREATE OR REPLACE VIEW {STAT_BUSES} AS SELECT "  # noqa: S608
        "(row_number() OVER (ORDER BY name))::BIGINT AS bid, * FROM ("
        f'SELECT DISTINCT ON (name) name, {selected} FROM "{view}" ORDER BY {order})'
    )


def _match(column: str, value: str | list[str], present: str) -> str:
    """pypsa's carrier match: exact when `value` is a present carrier, else a regex."""
    if isinstance(value, str):
        return (
            f"CASE WHEN {present} THEN {column} = {lit(value)} "
            f"ELSE regexp_matches({column}, {lit(value)}) END"
        )
    values = ", ".join(lit(v) for v in value) or "NULL"
    return f"{column} IN ({values})"


def _bus_carrier_filter(sql: RecordSQL, bus_carrier: str | list[str] | None) -> str:
    if bus_carrier is None:
        return "TRUE"
    present = "FALSE"
    if isinstance(bus_carrier, str):
        found = sql.query(
            f"SELECT count(*) AS n FROM {STAT_BUSES} WHERE carrier = $c",  # noqa: S608
            {"c": bus_carrier},
        )
        present = "TRUE" if int(found["n"].iloc[0]) else "FALSE"
        if present == "FALSE":
            _check_regex(sql, "filters.bus_carrier", bus_carrier)
    return _match("bus_carrier", bus_carrier, present)


def _carrier_filter(
    sql: RecordSQL, carrier: str | list[str] | None, components: tuple[str, ...]
) -> tuple[str, str] | None:
    """(hit expression over the rows, where clause) for the `carrier` filter.

    Whether a string is exact or a regex depends on the carriers still
    present at that port after the earlier filters, so the presence test is a
    window over (component, port_index). A type without a `carrier` column is
    never filtered, as in pypsa.
    """
    if carrier is None:
        return None
    unfiltered = [c for c in components if "carrier" not in sql.static_columns(c)]
    if unfiltered:
        skip = ", ".join(lit(c) for c in unfiltered)
        bypass = f"component IN ({skip}) OR "
    else:
        bypass = ""
    if isinstance(carrier, str):
        if not _is_a_carrier(sql, carrier, components):
            _check_regex(sql, "filters.carrier", carrier)
        present = (
            "bool_or(carrier = "
            f"{lit(carrier)}) OVER (PARTITION BY component, port_index)"
        )
        return present, f"{bypass}({_match('carrier', carrier, '_hit')})"
    return "NULL", f"{bypass}({_match('carrier', carrier, 'FALSE')})"


def _is_a_carrier(sql: RecordSQL, name: str, components: tuple[str, ...]) -> bool:
    """Whether some component of `components` carries exactly `name`."""
    for c in components:
        if "carrier" not in sql.static_columns(c):
            continue
        found = sql.query(
            f'SELECT count(*) AS n FROM "{sql.static(c)}" WHERE carrier = $c',  # noqa: S608
            {"c": name},
        )
        if int(found["n"].iloc[0]):
            return True
    return False


def _check_regex(sql: RecordSQL, field: str, pattern: str) -> None:
    """Refuse a `pattern` the record's regex engine (RE2) cannot compile."""
    try:
        sql.query("SELECT regexp_matches('', $p)", {"p": pattern})
    except RecordError as exc:
        msg = f"{field}: {pattern!r} is not a valid regular expression"
        raise StatisticsQueryError(msg) from exc
