"""The SQL views over an opened record, for every consumer that writes SQL.

The record's own layout is rebuilt here into the stable named SQL views every
consumer reads: `static_<C>`, `conn_<C>`, `input_<a>`, `output_<a>`,
`dim_snapshot`, `snapshot_weightings`, `period_weightings`,
`scenario_weightings`, `network_meta` (typed as `RecordMeta`) and
`network_metadata` (the network's `n.meta`, one row per top-level key).
It also pages a component's static and connection tables (`component_page`,
`static_table`, `connection_table`).

`record_views` builds on `kernel.record` (the datarecord adapter), never the
other way round.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import operator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache, cached_property, reduce
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypedDict, cast

import narwhals as nw
import pandas as pd
import pypsa
from pypsa.components.types import all_components
from pypsa.descriptors import _update_ports_component_attrs
from pypsa.network.io.datarecord import port_columns, pypsa_name, record_name

from pypsa_app.backend.kernel.record import (
    BOOKKEEPING_COLUMNS,
    LONG_COLUMNS,
    NAME_COLUMN,
    ComponentNotFoundError,
    CorruptRecordError,
    RecordError,
    corrupt,
    open_record,
)
from pypsa_app.backend.utils.serializers import is_nonfinite_float, sanitize_metadata

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from duckdb import DuckDBPyRelation

    from pypsa_app.backend.kernel.record import OpenRecord


class ComponentPage(TypedDict):
    """One page of a component's static table, as ComponentDataResponse expects."""

    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


# The table client switches on `bool` and on an `int`/`float` prefix, so the
# dtype strings stay pandas' spelling rather than narwhals'.
_DTYPE_NAMES = {
    "Boolean": "bool",
    "String": "object",
    "Categorical": "object",
    "Enum": "object",
    "Date": "datetime64[ns]",
    "Datetime": "datetime64[ns]",
    "Duration": "timedelta64[ns]",
}


def component_page(  # noqa: PLR0913
    record_path: Path,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None = None,
    sort_dir: Literal["asc", "desc"] = "asc",
    search: str | None = None,
    name_eq: str | None = None,
) -> ComponentPage:
    """One page of `component`'s static table, read out of the record at `record_path`.

    Filtering, sorting and the slice are all pushed into the frame, so the only
    rows that leave the parquet files are the page itself plus the count behind
    `total`. A component table never loads the network.

    Static means non-varying, an attribute that varies over a snapshot lives in
    the record's long frames and is no column here.

    Raises `ComponentNotFoundError` for a component type the record does not hold.
    """
    with record_sql(record_path) as sql:
        return _component_page(
            sql,
            component,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            name_eq=name_eq,
        )


def _component_page(  # noqa: PLR0913
    sql: RecordSQL,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None,
    sort_dir: Literal["asc", "desc"],
    search: str | None,
    name_eq: str | None,
) -> ComponentPage:
    frame = nw.from_native(sql.con.table(sql.static(component)))
    schema = frame.collect_schema()
    columns = [
        name
        for name in schema.names()
        if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
    ]
    frame = frame.select(NAME_COLUMN, *columns)

    if name_eq is not None:
        frame = frame.filter(nw.col(NAME_COLUMN) == name_eq)
    if search:
        frame = frame.filter(_search_expr([NAME_COLUMN, *columns], search))

    total = int(frame.select(nw.len()).collect().rows()[0][0])

    if sort_by and (sort_by == NAME_COLUMN or sort_by in columns):
        frame = frame.sort(sort_by, descending=sort_dir == "desc")

    rows = _sliced(frame, offset, limit).collect().rows()
    return {
        "component": component,
        "columns": columns,
        "dtypes": {name: _dtype_name(schema[name]) for name in columns},
        "index": [str(row[0]) for row in rows],
        "data": [
            [None if is_nonfinite_float(value) else value for value in row[1:]]
            for row in rows
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def static_table(record_path: Path, component: str) -> pd.DataFrame | None:
    """`component`'s static frame, read straight out of the record at `record_path`.

    `name` is a column, not an index. `None` when the record holds no such
    component, rather than an error, so a caller checking several component
    types in a row does not need one `try` per type.
    """
    with record_sql(record_path) as sql:
        if component not in sql.components:
            return None
        return sql.query(f'SELECT * FROM "{sql.static(component)}"')  # noqa: S608


def connection_table(record_path: Path, component: str) -> pd.DataFrame | None:
    """`component`'s connection rows, with `name`, `bus`, `role` and `order_key`.

    One row per port a member has, `role` is `"input"`/`"output"` for a
    two-ended type and `"attached"` for a one-ported one, `order_key` is the
    port order pypsa wrote them in. `None` when the record holds no such
    component.
    """
    with record_sql(record_path) as sql:
        if component not in sql.connections:
            return None
        view = sql.connections_of(component)
        return sql.query(
            f'SELECT name, bus, role, order_key FROM "{view}"'  # noqa: S608
        )


def _search_expr(columns: list[str], search: str) -> nw.Expr:
    """Case-insensitive substring match on any of `columns`, read as text.

    Non-regex, so a user typing `[` searches for a bracket. A null column reads
    as no match rather than as a null that would drop the row.
    """
    needle = search.lower()
    return reduce(
        operator.or_,
        (
            nw.col(name)
            .cast(nw.String)
            .str.to_lowercase()
            .str.contains(needle, literal=True)
            .fill_null(value=False)
            for name in columns
        ),
    )


def _sliced(frame: nw.LazyFrame[Any], offset: int, limit: int) -> nw.LazyFrame[Any]:
    """`frame` narrowed to the `offset`/`limit` window, still unexecuted.

    narwhals' lazy API has `head` but no offset, and taking `offset + limit`
    rows to throw the first `offset` away reads the whole table on a deep page.
    Every frame a record hands over is DuckDB-backed, so its own LIMIT is there.
    """
    relation = cast("DuckDBPyRelation", frame.to_native())
    return cast(
        "nw.LazyFrame[Any]", nw.from_native(relation.limit(limit, offset=offset))
    )


def _dtype_name(dtype: object) -> str:
    """A frame dtype as the pandas-style string the table client reads.

    Parameterised dtypes (`Datetime(time_unit='us', ...)`) drop their parameters.
    """
    base = str(dtype).split("(")[0]
    return _DTYPE_NAMES.get(base, base.lower())


class SourceSpec(TypedDict):
    """One manifest-declared input attribute, in this module's own vocabulary.

    `datarecord.AttributeSpec` never leaves the kernel, a caller building a
    source catalog gets this instead.

    `dtype` is the DuckDB type the record door actually serves for the
    attribute - `"DOUBLE"` for a varying one, since `attribute()`'s long view
    always casts `value` to DOUBLE regardless of what the manifest declares.
    `time_varying` is whether the manifest declares any dims for the
    attribute (a long input row rather than a wide static column).
    `connection` is whether it is scoped to a component's connection (a port)
    rather than the component itself, e.g. a `Link`'s per-port `efficiency`.
    Non-finite defaults (`inf` capacity bounds) pass through as-is, cleaning
    one for a response is the caller's job.
    """

    dtype: str
    default: Any
    unit: str | None
    time_varying: bool
    connection: bool


# Prefix keeping internal view names clear of the public ones.
_INTERNAL_PREFIX = "_rec_"

# Record attributes that are not component attributes.
_NON_ATTRIBUTES = frozenset({"port", "geometry", "shape_name"})

# Port label to role: '' is a one-port's bus, '0' the input side, the rest outputs.
_ROLE_SQL = (
    "CASE p.value WHEN '' THEN 'attached' WHEN '0' THEN 'input' ELSE 'output' END"
)
_ORDER_KEY_SQL = "CASE p.value WHEN '' THEN 0 ELSE CAST(p.value AS INTEGER) END"

# Typed empty selects, so joins against an absent shared frame still bind.
_EMPTY_FRAMES = {
    "entity": "SELECT NULL::VARCHAR AS entity, NULL::VARCHAR AS entity_type",
    "port": (
        "SELECT NULL::VARCHAR AS entity, NULL::VARCHAR AS bus, NULL::VARCHAR AS value"
    ),
    "connection": "SELECT NULL::VARCHAR AS entity, NULL::VARCHAR AS bus",
    "carrier": "SELECT NULL::VARCHAR AS entity, NULL::VARCHAR AS carrier",
}


@dataclass(frozen=True)
class PeriodWeighting:
    """One investment period's objective weighting and length in years."""

    period: int
    objective: float
    years: float


@dataclass(frozen=True)
class ScenarioWeight:
    """One stochastic scenario and its probability weight."""

    scenario: str
    weight: float


@dataclass(frozen=True)
class RecordMeta:
    """The network-level facts a record carries beside its components."""

    objective: float | None
    objective_constant: float | None
    periods: tuple[PeriodWeighting, ...]
    scenarios: tuple[ScenarioWeight, ...]
    multi_period: bool

    @property
    def solved(self) -> bool:
        """Whether the network carries an objective value."""
        return self.objective is not None

    @property
    def stochastic(self) -> bool:
        """Whether the network has scenarios."""
        return bool(self.scenarios)


def record_meta(record_path: Path) -> RecordMeta:
    """The `RecordMeta` of the record at `record_path`."""
    with record_sql(record_path) as sql:
        return sql.meta


def _optional_float(value: object, fact: str) -> float | None:
    try:
        return None if value is None else float(cast("Any", value))
    except (TypeError, ValueError) as exc:
        msg = f"the stored record is malformed: {fact} is not a number"
        raise CorruptRecordError(msg) from exc


class _Column(NamedTuple):
    """One pypsa column of an entity type, and where the record keeps it."""

    pypsa: str
    record: str
    # None for an entity-addressed attribute.
    port: str | None
    output: bool


@cache
def _ported_network(labels: tuple[str, ...]) -> pypsa.Network:
    """An empty network whose Link/Process carry a port for every one of `labels`.

    Mirrors pypsa's reader expansion (`bus2`, `p2`, ...). Cached, never mutate it.
    """
    n = pypsa.Network()
    wanted = [f"bus{label}" for label in labels if label]
    if wanted:
        _update_ports_component_attrs(n, where=wanted, c_name=["Link", "Process"])
    return n


def _type_columns(
    n: pypsa.Network, ctype: str, custom: dict[str, str]
) -> list[_Column]:
    """Every pypsa column of `ctype` (inputs and outputs) with its record address."""
    c = n.components[ctype]
    ports = port_columns(c)
    columns = []
    for pcol in c.defaults.index:
        if pcol in ("name", "carrier"):
            continue
        stem, port = ports.get(pcol, (pcol, None))
        record = record_name(ctype, stem) if port is None else stem
        output = str(c.defaults.loc[pcol, "status"]).startswith("Output")
        columns.append(_Column(pcol, record, port, output))
    registry = set(c.defaults.index)
    columns.extend(
        _Column(pcol, record, None, output=False)
        for record, pcol in custom.items()
        if pcol not in registry
    )
    return columns


def _is_registry_type(ctype: str) -> bool:
    """Whether pypsa's component registry knows `ctype`."""
    return ctype in {ct.name for ct in all_components.values()}


def _duckdb_type(dtype: object) -> str:
    """A narwhals dtype as its DuckDB name."""
    if isinstance(dtype, nw.Boolean):
        return "BOOLEAN"
    if isinstance(dtype, nw.Datetime):
        return "TIMESTAMP"
    if isinstance(dtype, nw.Float32 | nw.Float64):
        return "DOUBLE"
    if isinstance(dtype, nw.Int8 | nw.Int16 | nw.Int32 | nw.Int64):
        return "BIGINT"
    return "VARCHAR"


def _literal(value: object) -> str:
    """A manifest default (or a type/port label) as a SQL literal."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isinf(value):
            sign = "-" if value < 0 else ""
            return f"CAST('{sign}Infinity' AS DOUBLE)"
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _nullable(value: float | None) -> str:
    """A float as a SQL literal, `NULL` for none."""
    return "NULL" if value is None else _literal(value)


# The weighting columns a snapshot carries, in view order.
_WEIGHTINGS = ("objective", "generators", "stores")


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


class RecordSQL:
    """Named DuckDB views over one record, for callers that write their own SQL.

    Every view lives on the record's own connection and is created at most
    once per instance, the first time it is asked for. A caller that wants a
    frame reader instead of raw SQL should use one of the functions above.
    """

    def __init__(self, record: OpenRecord) -> None:
        self._record = record
        self.con = record.con
        meta = record.schema.meta.get("pypsa") or {}
        custom = meta.get("custom_attributes") or {}
        self._internal: set[str] = set()
        self._views: set[str] = set()

        self.components = frozenset(record.entity_types)
        network = _ported_network(self._port_labels())
        known = [ctype for ctype in self.components if _is_registry_type(ctype)]
        self._custom = {ctype: dict(custom.get(ctype) or {}) for ctype in known}
        self._ports = {
            ctype: port_columns(network.components[ctype]) for ctype in known
        }
        self._defaults = {ctype: network.components[ctype].defaults for ctype in known}
        self._columns = {
            ctype: _type_columns(network, ctype, self._custom[ctype]) for ctype in known
        }
        self.connections = self._connected_types()
        self.outputs = frozenset(
            col.pypsa
            for columns in self._columns.values()
            for col in columns
            if col.output and col.record in record.outputs
        )
        self.snapshot_count = self._snapshot_count()
        self._timestamp = isinstance(
            record.schema.dimensions["timestep"].dtype, nw.Datetime
        )

    def static(self, component: str) -> str:
        """The `static_<component>` view name, the component's whole static frame.

        Raises `ComponentNotFoundError` when the record holds no such component.
        """
        view = f"static_{component}"
        if component not in self.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        if view not in self._views:
            self._create(view, self._static_sql(component))
        return view

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        """The manifest's declared input-attribute specs for `component`.

        `{}` for a type the manifest does not declare - an absent
        declaration, not an error, since a source catalog build asks every
        component type in turn. Port stems are expanded to one entry per
        pypsa column (`efficiency`, `efficiency2`, ...). Connection-addressed
        attributes that do not vary in time (`bus0`, ...) are left out, as no
        view serves them as a value.

        A varying attribute's `dtype` is `"DOUBLE"` regardless of what the
        manifest declares, since `attribute()`'s long view always casts
        `value` to DOUBLE.
        """
        schema = self._record.schema
        grants = schema.types.get(component)
        if grants is None or component not in self.components:
            return {}
        by_stem: dict[str, list[str]] = {}
        for pcol, (stem, _port) in self._ports.get(component, {}).items():
            by_stem.setdefault(stem, []).append(pcol)
        specs: dict[str, SourceSpec] = {}
        for record, grant in grants.attributes.items():
            if record in _NON_ATTRIBUTES:
                continue
            spec = schema.attributes[record]
            connection = "connection" in spec.dims
            targets = (
                by_stem.get(record, [])
                if connection
                else [self._pypsa_column(component, record)]
            )
            varying = "timestep" in spec.dims
            if connection and not varying:
                # No static view carries a connection-addressed value: the
                # ports' buses are the connection view's.
                continue
            for pcol in targets:
                specs[pcol] = {
                    "dtype": "DOUBLE" if varying else _duckdb_type(spec.dtype),
                    "default": grant.default,
                    "unit": grant.unit,
                    "time_varying": varying,
                    "connection": connection,
                }
        return specs

    def static_columns(self, component: str) -> dict[str, str]:
        """`component`'s static frame, column name to DuckDB type.

        Bookkeeping columns (`name`, `scenario`, `order_key`) are how a
        record files a row, not attributes of the component, and are
        excluded. Raises `ComponentNotFoundError` like `static()`.
        """
        view = self.static(component)
        relation = self.con.table(view)
        return {
            name: str(dtype)
            for name, dtype in zip(relation.columns, relation.types, strict=True)
            if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
        }

    def connections_of(self, component: str) -> str:
        """The `conn_<component>` view name, the component's connection rows.

        Raises `ComponentNotFoundError` when the record holds no connection
        rows for such a component.
        """
        view = f"conn_{component}"
        if component not in self.connections:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        if view not in self._views:
            sql = (
                f"SELECT c.entity AS name, c.bus AS bus, {_ROLE_SQL} AS role, "  # noqa: S608
                f"{_ORDER_KEY_SQL} AS order_key "
                f"FROM {self._shared('connection')} c "
                f"JOIN {self._shared('port')} p "
                "ON p.entity = c.entity AND p.bus = c.bus "
                f"JOIN {self._shared('entity')} e ON e.entity = c.entity "
                f"WHERE e.entity_type = {_literal(component)}"
            )
            self._create(view, sql)
        return view

    def output(self, attribute: str) -> str:
        """The `output_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such output attribute, rather than
        an error, since an absent output means every value is 0.
        """
        return self._long_view("output", attribute)

    def attribute(self, attribute: str) -> str:
        """The `input_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such input attribute.
        """
        return self._long_view("input", attribute)

    def query(self, sql: str, params: dict[str, object] | None = None) -> pd.DataFrame:
        """Run `sql` against the record's connection, its views included."""
        try:
            return cast("pd.DataFrame", self.con.execute(sql, params or {}).fetchdf())
        except Exception as exc:
            msg = "the record could not be queried"
            raise RecordError(msg) from exc

    @property
    def snapshot_axis(self) -> str:
        """The `dim_snapshot` view name, the record's whole snapshot axis.

        One column, `snapshot`. Created lazily like the others.
        """
        view = "dim_snapshot"
        if view not in self._views:
            relation = cast(
                "DuckDBPyRelation", self._record.dims["timestep"].to_native()
            )
            with corrupt("the snapshot axis"):
                relation.project("timestep AS snapshot").create_view(view)
            self._views.add(view)
        return view

    @property
    def snapshot_is_timestamp(self) -> bool:
        """Whether the snapshot axis holds timestamps rather than positions.

        An Int64 axis is positional.
        """
        return self._timestamp

    @property
    def snapshot_weightings(self) -> str:
        """The `snapshot_weightings` view name.

        Columns `period`, `snapshot`, `objective`, `generators`, `stores`, one
        row per snapshot. `period` is NULL on a single-period record.
        """
        view = "snapshot_weightings"
        if view not in self._views:
            relation = self._record.dims["timestep"]
            raw = self._frame(f"{_INTERNAL_PREFIX}timestep", relation)
            multi_period = "period" in self._record.schema.dimensions["timestep"].within
            period = "CAST(period AS BIGINT)" if multi_period else "NULL::BIGINT"
            weights = ", ".join(
                f"CAST({col} AS DOUBLE) AS {col}" for col in _WEIGHTINGS
            )
            snapshot = f"CAST(timestep AS {self._null_types['snapshot']}) AS snapshot"
            self._create(
                view,
                f"SELECT {period} AS period, {snapshot}, {weights} FROM {raw}",  # noqa: S608
            )
        return view

    @property
    def period_weightings(self) -> str:
        """The `period_weightings` view name: `period`, `objective`, `years`.

        Empty on a single-period record.
        """
        view = "period_weightings"
        if view not in self._views:
            sql = (
                "SELECT CAST(NULL AS BIGINT) AS period, "
                "CAST(NULL AS DOUBLE) AS objective, "
                "CAST(NULL AS DOUBLE) AS years WHERE FALSE"
            )
            if "period" in self._record.dims:
                raw = self._frame(
                    f"{_INTERNAL_PREFIX}period", self._record.dims["period"]
                )
                sql = (
                    "SELECT CAST(period AS BIGINT) AS period, "  # noqa: S608
                    "CAST(period_objective AS DOUBLE) AS objective, "
                    f"CAST(years AS DOUBLE) AS years FROM {raw}"
                )
            self._create(view, sql)
        return view

    @property
    def scenario_weightings(self) -> str:
        """The `scenario_weightings` view name: `scenario`, `weight`.

        Empty on a deterministic record.
        """
        view = "scenario_weightings"
        if view not in self._views:
            sql = (
                "SELECT CAST(NULL AS VARCHAR) AS scenario, "
                "CAST(NULL AS DOUBLE) AS weight WHERE FALSE"
            )
            if "scenario" in self._record.dims:
                raw = self._frame(
                    f"{_INTERNAL_PREFIX}scenario", self._record.dims["scenario"]
                )
                sql = (
                    "SELECT CAST(scenario AS VARCHAR) AS scenario, "  # noqa: S608
                    f"CAST(scenario_weight AS DOUBLE) AS weight FROM {raw}"
                )
            self._create(view, sql)
        return view

    @property
    def network_meta(self) -> str:
        """The `network_meta` view name, one row of the network-level facts.

        `objective`, `objective_constant`, `solved`, `multi_period`,
        `period_count` and `scenario_count`.
        """
        view = "network_meta"
        if view not in self._views:
            meta = self.meta
            self._create(
                view,
                f"SELECT CAST({_nullable(meta.objective)} AS DOUBLE) AS objective, "
                f"CAST({_nullable(meta.objective_constant)} AS DOUBLE) "
                "AS objective_constant, "
                f"{_literal(meta.solved)} AS solved, "
                f"{_literal(meta.multi_period)} AS multi_period, "
                f"CAST({len(meta.periods)} AS BIGINT) AS period_count, "
                f"CAST({len(meta.scenarios)} AS BIGINT) AS scenario_count",
            )
        return view

    @property
    def network_metadata(self) -> str:
        """The `network_metadata` view name, one row per top-level `n.meta` key.

        `key` is the key, `value` its value serialised as JSON, so a nested
        value is reachable with DuckDB's JSON functions. An empty meta is the
        view with zero rows.
        """
        view = "network_metadata"
        if view not in self._views:
            meta = (self._record.schema.meta.get("pypsa") or {}).get("meta") or {}
            parts = [
                f"SELECT {_literal(key)} AS key, "
                f"CAST({_literal(json.dumps(value))} AS JSON) AS value"
                for key, value in meta.items()
            ] or [
                (
                    "SELECT CAST(NULL AS VARCHAR) AS key, "
                    "CAST(NULL AS JSON) AS value WHERE FALSE"
                )
            ]
            self._create(view, " UNION ALL ".join(parts))
        return view

    @cached_property
    def meta(self) -> RecordMeta:
        """The network-level facts, read once from the manifest and axis frames."""
        record = self._record
        attributes = (record.schema.meta.get("pypsa") or {}).get("attributes") or {}
        periods: tuple[PeriodWeighting, ...] = ()
        if "period" in record.dims:
            rows = self.query(
                f'SELECT period, objective, years FROM "{self.period_weightings}" '  # noqa: S608
                "ORDER BY period"
            ).itertuples(index=False)
            periods = tuple(
                PeriodWeighting(int(p), float(o), float(y)) for p, o, y in rows
            )
        scenarios: tuple[ScenarioWeight, ...] = ()
        if "scenario" in record.dims:
            rows = self.query(
                f'SELECT scenario, weight FROM "{self.scenario_weightings}" '  # noqa: S608
                "ORDER BY scenario"
            ).itertuples(index=False)
            scenarios = tuple(ScenarioWeight(str(s), float(w)) for s, w in rows)
        return RecordMeta(
            objective=_optional_float(attributes.get("_objective"), "its objective"),
            objective_constant=_optional_float(
                attributes.get("_objective_constant"), "its objective constant"
            ),
            periods=periods,
            scenarios=scenarios,
            multi_period="period" in record.schema.dimensions["timestep"].within,
        )

    def materialize_views(self) -> list[str]:
        """Create every view this record can serve, and return their names sorted.

        Everything is created up front, so a caller writing its own SQL sees
        the whole schema, not only the views an earlier lookup created.
        """
        for component in self.components:
            self.static(component)
        for component in self.connections:
            self.connections_of(component)
        for name in self.outputs:
            self.output(name)
        varying = {
            attribute
            for component in self.components
            for attribute, spec in self.attribute_specs(component).items()
            if spec["time_varying"]
        }
        for attribute in varying:
            self.attribute(attribute)
        _ = self.snapshot_axis
        _ = self.snapshot_weightings
        _ = self.period_weightings
        _ = self.scenario_weightings
        _ = self.network_meta
        _ = self.network_metadata
        return sorted(self._views)

    # -- internals ----------------------------------------------------------

    def _pypsa_column(self, component: str, record: str) -> str:
        """The pypsa column an entity-addressed record attribute is."""
        return str(self._custom[component].get(record, pypsa_name(component, record)))

    def _create(self, view: str, sql: str) -> None:
        with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} view"):
            self.con.execute(f"CREATE OR REPLACE VIEW {_quoted(view)} AS {sql}")
        self._views.add(view)

    def _frame(
        self, view: str, relation: object, select: str = "SELECT *", tail: str = ""
    ) -> str:
        """The quoted internal view `view` over a record frame, made once."""
        if view not in self._internal:
            native = cast("DuckDBPyRelation", cast("Any", relation).to_native())
            raw = f"{view}_raw"
            with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} frame"):
                native.create_view(raw)
                self.con.execute(
                    f"CREATE OR REPLACE VIEW {_quoted(view)} AS "
                    f"{select} FROM {_quoted(raw)} {tail}"
                )
            self._internal.add(view)
        return _quoted(view)

    def _shared(self, kind: str) -> str:
        """An internal view over one of the record's shared frames.

        `entity` is (entity, entity_type), `port` the distinct (entity, bus,
        port label) rows, `connection` the distinct (entity, bus) rows and
        `carrier` one carrier per entity. An absent frame reads as no rows.
        """
        view = f"{_INTERNAL_PREFIX}{kind}"
        record = self._record
        frames, key, select, tail = {
            "entity": (
                record.dims,
                "entity",
                "SELECT entity, entity_type",
                "",
            ),
            "port": (
                record.attributes,
                "port",
                "SELECT DISTINCT entity, bus, value",
                "",
            ),
            "connection": (
                record.groups,
                "connection",
                "SELECT DISTINCT entity, bus",
                "",
            ),
            "carrier": (
                record.groups,
                "carrier",
                "SELECT entity, min(carrier) AS carrier",
                "GROUP BY entity",
            ),
        }[kind]
        try:
            relation = frames[key]
        except KeyError:
            # A record with no rows for the frame has no file for it either.
            if view not in self._internal:
                self.con.execute(
                    f"CREATE OR REPLACE VIEW {_quoted(view)} AS "
                    f"{_EMPTY_FRAMES[kind]} WHERE FALSE"
                )
                self._internal.add(view)
            return _quoted(view)
        return self._frame(view, relation, select, tail)

    def _port_labels(self) -> tuple[str, ...]:
        with corrupt("its port labels"):
            rows = self.con.execute(
                f"SELECT DISTINCT value FROM {self._shared('port')} ORDER BY value"  # noqa: S608
            ).fetchall()
        return tuple(str(row[0]) for row in rows if row[0] is not None) or ("",)

    def _connected_types(self) -> frozenset[str]:
        with corrupt("its connections"):
            rows = self.con.execute(
                f"SELECT DISTINCT e.entity_type FROM {self._shared('connection')} c "  # noqa: S608
                f"JOIN {self._shared('entity')} e ON e.entity = c.entity"
            ).fetchall()
        return frozenset(str(row[0]) for row in rows) & self.components

    def _snapshot_count(self) -> int:
        relation = cast("DuckDBPyRelation", self._record.dims["timestep"].to_native())
        with corrupt("the snapshot axis"):
            row = relation.aggregate("count(*) AS n").fetchone()
        return int(row[0]) if row else 0

    def _static_sql(self, component: str) -> str:
        """The `static_<component>` select: the wide frame refilled with defaults.

        The writer drops default cells, so each column is cast to its declared
        type and filled from the type's default.
        """
        schema = self._record.schema
        frame = self._frame(
            f"{_INTERNAL_PREFIX}et_{component}",
            self._record.entity_types[component],
            "SELECT *, row_number() OVER () AS _member_order",
        )
        present = set(self.con.table(frame.strip('"')).columns)
        select = ["t.entity AS name"]
        for record, grant in schema.types[component].attributes.items():
            if record in _NON_ATTRIBUTES:
                continue
            spec = schema.attributes[record]
            if "timestep" in spec.dims or "connection" in spec.dims:
                continue
            duck = _duckdb_type(spec.dtype)
            value = (
                f"CAST(t.{_quoted(record)} AS {duck})"
                if record in present
                else f"CAST(NULL AS {duck})"
            )
            if grant.default is not None:
                value = f"COALESCE({value}, {_literal(grant.default)})"
            select.append(
                f"{value} AS {_quoted(self._pypsa_column(component, record))}"
            )
        joins = ""
        defaults = self._defaults[component]
        if "carrier" in defaults.index:
            default = defaults.loc["carrier", "default"]
            select.append(f"COALESCE(c.carrier, {_literal(default)}) AS carrier")
            joins = f" LEFT JOIN {self._shared('carrier')} c ON c.entity = t.entity"
        if "scenario" in present:
            select.append("t.scenario AS scenario")
        # Keeps the record's own member order, which a join would not.
        return (
            f"SELECT {', '.join(select)} FROM {frame} t{joins} "  # noqa: S608
            "ORDER BY t._member_order"
        )

    def _long_view(self, prefix: str, attribute: str) -> str:
        if not attribute.isidentifier():
            msg = f"Attribute '{attribute}' is not a valid view name"
            raise RecordError(msg)
        view = f"{prefix}_{attribute}"
        if view in self._views:
            return view
        output = prefix == "output"
        frames = self._record.outputs if output else self._record.attributes
        # (record attribute, port) address to the types it holds `attribute` for.
        addresses: dict[tuple[str, str | None], list[str]] = {}
        for ctype, columns in self._columns.items():
            for col in columns:
                if (
                    col.pypsa == attribute
                    and col.output == output
                    and col.record in frames
                    and col.record != "port"
                ):
                    addresses.setdefault((col.record, col.port), []).append(ctype)
        parts = [
            self._long_part(output, attribute, record, port, types)
            for (record, port), types in addresses.items()
        ] or [self._empty_long(attribute)]
        self._create(view, " UNION ALL ".join(parts))
        return view

    @property
    def _null_types(self) -> dict[str, str]:
        return {
            "bus": "VARCHAR",
            "snapshot": "TIMESTAMP" if self._timestamp else "BIGINT",
            "period": "BIGINT",
            "scenario": "VARCHAR",
            "breakpoint": "DOUBLE",
        }

    def _empty_long(self, attribute: str) -> str:
        nulls = self._null_types
        cols = ", ".join(
            "CAST(NULL AS DOUBLE) AS value"
            if c == "value"
            else f"CAST({_literal(attribute)} AS VARCHAR) AS attribute"
            if c == "attribute"
            else f"CAST(NULL AS {nulls.get(c, 'VARCHAR')}) AS {c}"
            for c in LONG_COLUMNS
        )
        return f"SELECT {cols} WHERE FALSE"

    def _long_part(
        self,
        output: bool,  # noqa: FBT001
        attribute: str,
        record: str,
        port: str | None,
        types: list[str],
    ) -> str:
        """One select of a long view: `record`'s rows of `types`, as `LONG_COLUMNS`."""
        nulls = self._null_types
        frames = self._record.outputs if output else self._record.attributes
        kind = "out" if output else "in"
        frame = self._frame(f"{_INTERNAL_PREFIX}{kind}_{record}", frames[record])
        present = set(self.con.table(frame.strip('"')).columns)

        def column(source: str, target: str) -> str:
            if source in present:
                return f"CAST(t.{source} AS {nulls[target]}) AS {target}"
            return f"CAST(NULL AS {nulls[target]}) AS {target}"

        entities = ", ".join(_literal(t) for t in types)
        joins = (
            f"JOIN {self._shared('entity')} e "
            f"ON e.entity = t.entity AND e.entity_type IN ({entities})"
        )
        if port is not None:
            joins += (
                f" JOIN {self._shared('port')} p ON p.entity = t.entity "
                f"AND p.bus = t.bus AND p.value = {_literal(port)}"
            )
        select = [
            "t.entity AS name",
            column("bus", "bus")
            if port is not None
            else "CAST(NULL AS VARCHAR) AS bus",
            column("timestep", "snapshot"),
            column("period", "period"),
            column("scenario", "scenario"),
            f"CAST({_literal(attribute)} AS VARCHAR) AS attribute",
            column("breakpoint", "breakpoint"),
            "TRY_CAST(t.value AS DOUBLE) AS value",
        ]
        return f"SELECT {', '.join(select)} FROM {frame} t {joins}"  # noqa: S608


@contextmanager
def record_sql(record_path: Path) -> Iterator[RecordSQL]:
    """A `RecordSQL` door onto the record at `record_path`.

    A context manager so the views' lifetime is scoped to the block, even
    though closing the record's own in-memory connection would drop them
    anyway.
    """
    record = open_record(record_path)
    try:
        yield RecordSQL(record)
    finally:
        record.con.close()


# A record holding any of these output frames has been solved: pypsa's own
# `objective` never survives the round trip (read-only, so datarecord skips
# it), the optimised capacities and flows do.
RESULT_OUTPUTS: frozenset[str] = frozenset(
    {"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"}
)


def has_results(path: Path) -> bool:
    """Whether the record at `path` holds optimisation results.

    Reads the record's output listing through the SQL door, so the record-side
    frame names are mapped back to pypsa's before the `RESULT_OUTPUTS` check.
    A probe: a path that cannot be opened as a record reports False rather
    than raising, since every caller wants a summary flag, not a refusal.
    """
    try:
        with record_sql(path) as sql:
            return bool(sql.outputs & RESULT_OUTPUTS)
    except Exception:  # noqa: BLE001 - probe; False is the whole report
        logger.debug("record at %s not readable, reported unsolved", path)
        return False


class RecordInfo(TypedDict):
    """A record's headline facts: axes, component counts, `n.meta` and facets."""

    dimensions: dict[str, Any]
    components_count: dict[str, int]
    meta: dict[str, Any]
    facets: dict[str, Any] | None


def _axis_info(idx: pd.Index) -> dict[str, Any]:
    """Count, and for a timestamp axis start, end and inferred freq."""
    info: dict[str, Any] = {"count": len(idx)}
    if len(idx) and isinstance(idx, pd.DatetimeIndex):
        info["start"] = idx[0].isoformat()
        info["end"] = idx[-1].isoformat()
    if len(idx) >= 3 and isinstance(idx, pd.DatetimeIndex):  # noqa: PLR2004
        with contextlib.suppress(ValueError, TypeError):
            info["freq"] = pd.infer_freq(idx)
    return info


def _plain(value: object) -> object:
    """A numpy scalar as its Python value."""
    return value.item() if hasattr(value, "item") else value


def _carrier_facets(sql: RecordSQL) -> dict[str, dict[str, Any]]:
    """Each carrier a bus uses, with the finite attributes its Carrier row sets."""
    if "Bus" not in sql.components:
        return {}
    bus_view = sql.static("Bus")
    if "carrier" not in sql.static_columns("Bus"):
        return {}
    used = sql.query(
        f'SELECT DISTINCT carrier FROM "{bus_view}" WHERE carrier IS NOT NULL'  # noqa: S608
    )["carrier"]
    attributes: dict[str, dict[str, Any]] = {}
    if "Carrier" in sql.components:
        columns = list(sql.static_columns("Carrier"))
        frame = sql.query(
            f"SELECT name, {', '.join(f'{_quoted(c)}' for c in columns)} "  # noqa: S608
            f'FROM "{sql.static("Carrier")}"'
        ).drop_duplicates("name")
        for row in frame.to_dict("records"):
            attributes[row["name"]] = {
                col: _plain(row[col])
                for col in columns
                if row[col] is not None and not is_nonfinite_float(row[col])
            }
    return {str(carrier): attributes.get(carrier, {}) for carrier in used}


def _countries(sql: RecordSQL) -> list[str]:
    if "Bus" not in sql.components or "country" not in sql.static_columns("Bus"):
        return []
    frame = sql.query(
        f'SELECT DISTINCT country FROM "{sql.static("Bus")}" '  # noqa: S608
        "WHERE country IS NOT NULL"
    )
    return sorted(str(c) for c in frame["country"])


def record_info(record_dir: Path) -> RecordInfo:
    """The headline facts of the record at `record_dir`, read lazily from it.

    Dimensions count the snapshot axis (with start, end and frequency when it
    holds timestamps), the investment periods and the scenarios. Component
    counts skip the `*Type` registries. Facets list the carriers buses use and
    the countries they sit in, `None` when neither is present.
    """
    with record_sql(record_dir) as sql:
        axis = sql.query(
            f'SELECT snapshot FROM "{sql.snapshot_axis}"'  # noqa: S608
        )
        snapshots = axis["snapshot"].drop_duplicates()
        timesteps = (
            pd.DatetimeIndex(snapshots)
            if sql.snapshot_is_timestamp
            else pd.Index(snapshots)
        )
        meta = sql.meta
        counts = {
            component: int(
                sql.query(
                    f'SELECT count(DISTINCT name) AS n FROM "{sql.static(component)}"'  # noqa: S608
                )["n"][0]
            )
            for component in sorted(sql.components)
            if not component.endswith("Type")
        }
        meta_view = sql.network_metadata
        meta_rows = sql.query(
            f'SELECT key, CAST(value AS VARCHAR) AS value FROM "{meta_view}"'  # noqa: S608
        )
        user_meta = {
            row.key: json.loads(row.value)
            for row in meta_rows.itertuples()
            if row.key is not None
        }
        facets: dict[str, Any] = {}
        if carriers := _carrier_facets(sql):
            facets["carriers"] = carriers
        if countries := _countries(sql):
            facets["countries"] = countries
        return {
            "dimensions": {
                "timesteps": _axis_info(timesteps),
                "periods": {"count": len(meta.periods)},
                "scenarios": {"count": len(meta.scenarios)},
            },
            "components_count": counts,
            "meta": sanitize_metadata(user_meta),
            "facets": facets or None,
        }
