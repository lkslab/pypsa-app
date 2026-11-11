"""The asset-port layer: one row per (component, scenario, name, port).

`prepare` builds the `stat_ports` table on a record's DuckDB connection for one
query. A view's window over a union of joins leaves the planner guessing its
size, so it hashed every metric join on the time-series side; the table gives
it the exact row count. Every statistic starts from these rows, so the filters
pypsa applies before it computes (the active-asset mask, `at_port`,
`bus_carrier`, `carrier`) live here once, and a metric only adds the values it
multiplies in.

`stat_ports` carries `pid` (a number unique to the row, which a metric joins
and groups by in place of the string columns), `component`, `scenario` (NULL on
a deterministic record), `name`, `port_index` and `port` (`""` for a one-port),
`bus` (`""` for a link's unused port), its `bid`, `bus_carrier` (NULL for an
unused port, so a `bus_carrier` filter never matches it), `carrier` (`""` when
the type has none), `active`, `build_year`, `lifetime`, `efficiency` and `sign`.
`efficiency` is pypsa's static `port_efficiency`, which reads as the attribute
default where the record keeps no static value (a series attribute, an unused
port). `sign` is -1 for every branch, else the static `sign`.

`stat_buses` is the buses' static view with one row per name, for the groupers
that read through the bus. A port carries its bus's `bid` (NULL for an unused
port) so a join on the bus hashes an integer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pandas as pd

from recordstats.errors import RecordReadError, StatisticsQueryError
from recordstats.groupers import GROUPERS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from recordstats.query import StatisticsQuery
    from recordstats.reader import RecordReader

__all__ = [
    "BRANCH_COMPONENTS",
    "ONE_PORT_COMPONENTS",
    "STAT_PORTS_ANY",
    "Computation",
    "check_bus_columns",
    "component_ports",
    "lit",
    "names_of",
    "period_expansion",
    "prepare",
    "same_key",
    "scenario_scope",
    "transmission_branches",
]

BRANCH_COMPONENTS = frozenset({"Line", "Link", "Process", "Transformer"})
ONE_PORT_COMPONENTS = frozenset(
    {"Generator", "Load", "ShuntImpedance", "StorageUnit", "Store"}
)

# Types whose ports are optional: a link has as many as its widest member.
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


def scenario_scope(
    reader: RecordReader, view: str, alias: str = "s"
) -> tuple[str, str]:
    """The scenario of `view`'s rows, as (expression, join to put after the view).

    A record files a type once, without a `scenario` column, when nothing in
    its static frame differs between scenarios, so those rows are crossed with
    the scenario list.
    """
    if not reader.meta.stochastic:
        return "NULL::VARCHAR", ""
    if "scenario" in reader.view_columns(view):
        return f"{alias}.scenario", ""
    return "sc.scenario", f'CROSS JOIN "{reader.scenario_weightings}" sc'


def in_scenario(column: str, scenario: str, *, stochastic: bool = True) -> str:
    """`column` holds the value of `scenario`, or holds one shared by every scenario.

    A deterministic record gets `TRUE`. DuckDB cannot hash an outer join whose
    condition mixes both sides in an `OR`, which is minutes over a full-year series.
    """
    if not stochastic:
        return "TRUE"
    return f"({column} IS NULL OR {column} IS NOT DISTINCT FROM {scenario})"


def names_of(ctx: Computation, c: str) -> str:
    """A subquery of the names of `c`'s ports, to restrict a series `c` joins to.

    DuckDB cannot push the other side's keys into a series scan under a left
    join, so this restricts the scan itself.
    """
    return f"(SELECT name FROM {ctx.ports} WHERE component = {lit(c)})"  # noqa: S608


def component_ports(ctx: Computation, c: str) -> list[int]:
    """The port indices of `c` that `stat_ports` holds rows for."""
    found = ctx.reader.query(
        f"SELECT DISTINCT port_index FROM {ctx.ports} "  # noqa: S608
        f"WHERE component = {lit(c)} ORDER BY port_index"
    )
    return [int(p) for p in found["port_index"]]


def period_expansion(reader: RecordReader, ports: str = "p") -> tuple[str, str]:
    """(period expression, join) fanning a port's rows out over its active periods.

    A deterministic single-period record keeps one row with a NULL period. In a
    multi-period one the join adds `pw`, the period weightings, so a metric can
    weigh by `pw.objective` or `pw.years`.
    """
    if not reader.meta.multi_period:
        return "NULL::BIGINT", ""
    join = (
        f'JOIN "{reader.period_weightings}" pw '
        f"ON pw.period >= {ports}.build_year "
        f"AND pw.period < {ports}.build_year + {ports}.lifetime"
    )
    return "pw.period", join


def same_key(left: str, right: str, *, varies: bool) -> str:
    """`left` and `right` are the same key, a constant `TRUE` where it never varies.

    A period or scenario column that is NULL throughout is stated as `TRUE`, so
    the join hashes one column fewer.
    """
    return f"{left} IS NOT DISTINCT FROM {right}" if varies else "TRUE"


def static_scenario(reader: RecordReader, view: str, alias: str, row: str = "p") -> str:
    """Restrict a static join on `view` to `row`'s scenario when the view has one."""
    if "scenario" in reader.view_columns(view):
        return f" AND {in_scenario(f'{alias}.scenario', f'{row}.scenario')}"
    return ""


@dataclass(frozen=True)
class Computation:
    """One record's query, ready for a metric to compute over.

    `groupby` is the resolved grouper tuple, `None` for `groupby=False`.
    `single_port` holds the components whose `at_port` resolved to exactly
    port 0, where pypsa makes capacities absolute.
    """

    reader: RecordReader
    query: StatisticsQuery
    components: tuple[str, ...]
    groupby: tuple[str, ...] | None
    single_port: frozenset[str]

    @property
    def ports(self) -> str:
        """The `stat_ports` table name."""
        return STAT_PORTS

    @property
    def buses(self) -> str:
        """The `stat_buses` view name."""
        return STAT_BUSES


def prepare(
    reader: RecordReader,
    query: StatisticsQuery,
    components: Sequence[str],
    default_groupby: tuple[str, ...] | None,
    *,
    check_groupby: bool = True,
) -> Computation:
    """Build `stat_ports` on `reader`'s connection and return the query's context.

    A grouper over a Bus column the record lacks is refused here unless
    `check_groupby` is off, for a metric that refuses it itself once it has rows.
    """
    present = tuple(
        c
        for c in sorted(set(components))
        if c in reader.connected and c in reader.components
    )
    groupby = _resolve_groupby(query, default_groupby)
    if check_groupby:
        check_bus_columns(reader, groupby)
    _create_buses(reader)

    filters = query.filters
    at_port = filters.at_port
    if at_port is None:
        at_port = "all" if filters.bus_carrier else [0]
    requested = {c: _port_list(reader, c, at_port) for c in present}
    single = frozenset(c for c, p in requested.items() if p == [0])
    ports = {c: _existing(reader, c, p) for c, p in requested.items()}

    parts: list[str] = []
    for c in present:
        parts.extend(_component_parts(reader, c, ports[c]))
    if not parts:
        parts = [_empty_ports()]
    base = " UNION ALL ".join(parts)

    bus_filter = _bus_carrier_filter(reader, filters.bus_carrier)
    carrier_filter = _carrier_filter(reader, filters.carrier, present)
    reader.query(
        f"CREATE OR REPLACE TEMP VIEW {STAT_PORTS_ANY} AS "  # noqa: S608
        f"SELECT * FROM ({base}) WHERE {bus_filter}"
    )
    final = f"SELECT * FROM ({base}) WHERE active AND {bus_filter}"  # noqa: S608
    if carrier_filter is not None:
        final = (
            f"SELECT * EXCLUDE (_hit) FROM (SELECT *, {carrier_filter[0]} AS _hit "  # noqa: S608
            f"FROM ({final})) WHERE {carrier_filter[1]}"
        )
    reader.query(
        f"CREATE OR REPLACE TEMP TABLE {STAT_PORTS} AS "  # noqa: S608
        "SELECT * FROM (SELECT (row_number() OVER (ORDER BY component, scenario, "
        f"name, port_index))::BIGINT AS pid, * FROM ({final})) ORDER BY pid"
    )
    return Computation(reader, query, present, groupby, single)


def transmission_branches(
    reader: RecordReader, bus_carrier: str | None
) -> pd.DataFrame:
    """Branches with at least two ports on one bus carrier, exact strings.

    Columns `component`, `name`, `carrier`, `bus_carrier`: one row per
    branch and carrier it transmits. `bus_carrier=None` considers every bus
    carrier, as pypsa's `get_transmission_branches` does.
    """
    _create_buses(reader)
    frames: list[pd.DataFrame] = []
    for c in sorted(BRANCH_COMPONENTS & reader.connected & reader.components):
        carrier = "s.carrier" if "carrier" in reader.static_columns(c) else "''"
        where = "" if bus_carrier is None else f"WHERE bb.carrier = {lit(bus_carrier)}"
        frames.append(
            reader.query(
                f"SELECT {lit(c)} AS component, s.name AS name, {carrier} AS carrier, "  # noqa: S608
                "bb.carrier AS bus_carrier "
                f'FROM "{reader.static_view(c)}" s '
                f'JOIN "{reader.connections_view(c)}" c ON c.name = s.name '
                f"JOIN {STAT_BUSES} bb ON bb.name = c.bus {where} "
                "GROUP BY ALL HAVING count(*) > 1 "
                "ORDER BY component, name, bus_carrier"
            )
        )
    if not frames:
        return pd.DataFrame(columns=["component", "name", "carrier", "bus_carrier"])
    return pd.concat(frames, ignore_index=True)


def _resolve_groupby(
    query: StatisticsQuery, default: tuple[str, ...] | None
) -> tuple[str, ...] | None:
    if query.groupby is False:
        return None
    if query.groupby is None:
        return default
    return tuple(query.groupby)


def check_bus_columns(reader: RecordReader, groupby: tuple[str, ...] | None) -> None:
    columns = reader.static_columns("Bus")
    for name in groupby or ():
        needed = GROUPERS[name].bus_column
        if needed is not None and needed not in columns:
            msg = f"groupby: the network's buses carry no {needed!r} column"
            raise StatisticsQueryError(msg)


def _port_count(reader: RecordReader, component: str) -> int:
    if component in ONE_PORT_COMPONENTS:
        return 1
    row = reader.query(
        f'SELECT max(order_key) AS k FROM "{reader.connections_view(component)}"'  # noqa: S608
    )
    top = row["k"].iloc[0]
    return 0 if pd.isna(top) else int(top) + 1


def _port_list(
    reader: RecordReader, component: str, at_port: int | list[int] | Literal["all"]
) -> list[int]:
    """The port indices pypsa's `_as_ports` resolves `at_port` to for `component`."""
    if at_port == "all":
        return list(range(_port_count(reader, component)))
    if isinstance(at_port, int):
        return [at_port]
    return list(at_port)


def _existing(reader: RecordReader, component: str, ports: list[int]) -> list[int]:
    """`ports` the component type has, as pypsa skips the others (`IndexError`)."""
    count = _port_count(reader, component)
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


def _component_parts(reader: RecordReader, c: str, ports: list[int]) -> list[str]:
    """The selects giving `c`'s asset-port rows for the ports in `ports`."""
    if not ports or (c in ONE_PORT_COMPONENTS and 0 not in ports):
        return []
    columns = reader.static_columns(c)
    static = reader.static_view(c)
    conn = reader.connections_view(c)
    scenario, cross = scenario_scope(reader, static)
    carrier = "s.carrier" if "carrier" in columns else "''"
    active = _active_expr(reader, columns)
    build_year = "CAST(s.build_year AS BIGINT)" if "build_year" in columns else "0"
    lifetime = "CAST(s.lifetime AS DOUBLE)" if "lifetime" in columns else f"{_INF}"
    branch = c in BRANCH_COMPONENTS
    sign = (
        "-1.0" if branch else ("CAST(s.sign AS DOUBLE)" if "sign" in columns else "1.0")
    )
    label = "''" if not branch else "CAST(k.order_key AS VARCHAR)"
    # A link's unused ports hold no connection row, yet pypsa counts them.
    sparse = c in SPARSE_PORT_COMPONENTS

    parts = []
    for efficiency, join, order_keys in _efficiency_parts(reader, c, ports, scenario):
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


def _active_expr(reader: RecordReader, columns: dict[str, str]) -> str:
    """pypsa's active-asset mask: `active`, and some period's window if multi-period."""
    active = "s.active" if "active" in columns else "TRUE"
    meta = reader.meta
    if not meta.multi_period or not {"build_year", "lifetime"} <= columns.keys():
        return active
    windows = " OR ".join(
        f"(s.build_year <= {p.period} AND {p.period} < s.build_year + s.lifetime)"
        for p in meta.periods
    )
    return f"({active} AND ({windows or 'FALSE'}))"


def _efficiency_parts(
    reader: RecordReader, c: str, ports: list[int], scenario: str
) -> list[tuple[str, str, list[int]]]:
    """(efficiency expression, extra join, order keys it covers) for `c`'s ports."""
    if c in ONE_PORT_COMPONENTS:
        return [("1.0", "", [0])]
    if c not in {"Link", "Process"}:
        return [("CASE WHEN c.order_key = 0 THEN -1.0 ELSE 1.0 END", "", ports)]
    specs = reader.attribute_specs(c)
    parts: list[tuple[str, str, list[int]]] = []
    for port in ports:
        if c == "Link" and port == 0:
            parts.append(("-1.0", "", [0]))
            continue
        attr = _coefficient(c, port)
        spec = specs.get(attr)
        default = None if spec is None else spec["default"]
        fallback = "1.0" if default is None else repr(float(default))
        view = reader.attribute_view(attr)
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


def _create_buses(reader: RecordReader) -> None:
    """`stat_buses`: the buses' static columns, one row per name, numbered `bid`."""
    columns = reader.static_columns("Bus")
    selected = ", ".join(
        f"{col} AS {col}" if col in columns else f"NULL::VARCHAR AS {col}"
        for col in ("carrier", "country", "location", "unit")
    )
    view = reader.static_view("Bus")
    shared = "scenario" not in reader.view_columns(view)
    order = "name" if shared else "name, scenario"
    reader.query(
        f"CREATE OR REPLACE TEMP VIEW {STAT_BUSES} AS SELECT "  # noqa: S608
        "(row_number() OVER (ORDER BY name))::BIGINT AS bid, * FROM ("
        f'SELECT DISTINCT ON (name) name, {selected} FROM "{view}" ORDER BY {order})'
    )


def _match(
    column: str, value: str | list[str], present: str, *, exact_only: bool = False
) -> str:
    """pypsa's carrier match: exact when `value` is a present carrier, else a regex.

    `exact_only` emits plain equality with no regex in it, for a carrier named
    like an uncompilable pattern: DuckDB compiles a constant pattern even in a
    branch that never runs.
    """
    if isinstance(value, str):
        if exact_only:
            return f"{column} = {lit(value)}"
        return (
            f"CASE WHEN {present} THEN {column} = {lit(value)} "
            f"ELSE regexp_matches({column}, {lit(value)}) END"
        )
    values = ", ".join(lit(v) for v in value) or "NULL"
    return f"{column} IN ({values})"


def _bus_carrier_filter(
    reader: RecordReader, bus_carrier: str | list[str] | None
) -> str:
    if bus_carrier is None:
        return "TRUE"
    present = "FALSE"
    if isinstance(bus_carrier, str):
        found = reader.query(
            f"SELECT count(*) AS n FROM {STAT_BUSES} WHERE carrier = $c",  # noqa: S608
            {"c": bus_carrier},
        )
        present = "TRUE" if int(found["n"].iloc[0]) else "FALSE"
        if present == "FALSE":
            _check_regex(reader, "filters.bus_carrier", bus_carrier)
        elif not _compiles(reader, bus_carrier):
            return _match("bus_carrier", bus_carrier, present, exact_only=True)
    return _match("bus_carrier", bus_carrier, present)


def _carrier_filter(
    reader: RecordReader, carrier: str | list[str] | None, components: tuple[str, ...]
) -> tuple[str, str] | None:
    """(hit expression over the rows, where clause) for the `carrier` filter.

    Exact or regex depends on the carriers still present at that port after
    the earlier filters, so the presence test is a window over
    (component, port_index). A type without a `carrier` column is never filtered.
    """
    if carrier is None:
        return None
    unfiltered = [c for c in components if "carrier" not in reader.static_columns(c)]
    if unfiltered:
        skip = ", ".join(lit(c) for c in unfiltered)
        bypass = f"component IN ({skip}) OR "
    else:
        bypass = ""
    if isinstance(carrier, str):
        exact_only = False
        if not _is_a_carrier(reader, carrier, components):
            _check_regex(reader, "filters.carrier", carrier)
        elif not _compiles(reader, carrier):
            exact_only = True
        present = (
            "bool_or(carrier = "
            f"{lit(carrier)}) OVER (PARTITION BY component, port_index)"
        )
        match = _match("carrier", carrier, "_hit", exact_only=exact_only)
        return present, f"{bypass}({match})"
    return "NULL", f"{bypass}({_match('carrier', carrier, 'FALSE')})"


def _is_a_carrier(reader: RecordReader, name: str, components: tuple[str, ...]) -> bool:
    """Whether some component of `components` carries exactly `name`."""
    for c in components:
        if "carrier" not in reader.static_columns(c):
            continue
        found = reader.query(
            f'SELECT count(*) AS n FROM "{reader.static_view(c)}" WHERE carrier = $c',  # noqa: S608
            {"c": name},
        )
        if int(found["n"].iloc[0]):
            return True
    return False


def _compiles(reader: RecordReader, pattern: str) -> bool:
    """Whether the record's regex engine (RE2) compiles `pattern`."""
    try:
        reader.query("SELECT regexp_matches('', $p)", {"p": pattern})
    except RecordReadError:
        return False
    return True


def _check_regex(reader: RecordReader, field: str, pattern: str) -> None:
    """Refuse a `pattern` the record's regex engine (RE2) cannot compile."""
    if not _compiles(reader, pattern):
        msg = f"{field}: {pattern!r} is not a valid regular expression"
        raise StatisticsQueryError(msg)
