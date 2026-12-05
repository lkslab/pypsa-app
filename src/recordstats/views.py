"""The per-record view registry, one `RecordViews` per opened record.

The record's layout is rebuilt into the stable named SQL views the reader and the
engine read: `static_<C>`, `conn_<C>`, `input_<a>`, `output_<a>`, `dim_snapshot`,
`snapshot_weightings`, `period_weightings`, `scenario_weightings`, `network_meta`
(typed as `RecordMeta`) and `network_metadata` (the network's `n.meta`, one row per
top-level key).

Nothing is computed at construction. The record's schema facts and every view are
built on first use, under a lock, so one instance serves many readers.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from functools import cache, cached_property
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict, cast

import narwhals as nw
import pypsa
from pypsa.components.types import all_components
from pypsa.descriptors import _update_ports_component_attrs
from pypsa.network.io.datarecord import port_columns, pypsa_name, record_name

from recordstats.errors import (
    ComponentNotFoundError,
    CorruptRecordError,
    RecordReadError,
)
from recordstats.record import (
    BOOKKEEPING_COLUMNS,
    LONG_COLUMNS,
    NAME_COLUMN,
    corrupt,
)

if TYPE_CHECKING:
    import pandas as pd
    from datarecord import Record
    from duckdb import DuckDBPyRelation


class SourceSpec(TypedDict):
    """One manifest-declared input attribute, in this module's own vocabulary.

    `datarecord.AttributeSpec` never leaves the kernel. `dtype` is the DuckDB type the
    record door serves, `"DOUBLE"` for a varying attribute since `attribute_view()`
    always casts `value` to DOUBLE. `time_varying` is whether the manifest declares
    dims for it, `connection` whether it is scoped to a component's connection (a
    port) rather than the component itself, e.g. a `Link`'s `efficiency`. Non-finite
    defaults (`inf` capacity bounds) pass through as-is. `description` is the
    attribute's own description, `None` when the record carries none.
    """

    dtype: str
    default: Any
    unit: str | None
    description: str | None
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


class RecordViews:
    """The named DuckDB views over one record, shared by every reader of it.

    Every view lives on the record's own connection and is created at most once, on
    first ask, under `lock`. The schema facts (`components`, `connected`, `outputs`,
    ...) are read on first use too.
    """

    def __init__(self, record: Record) -> None:
        self._record = record
        self.con = record.con
        self.lock = threading.RLock()
        self._internal: set[str] = set()
        self._views: set[str] = set()

    @cached_property
    def components(self) -> frozenset[str]:
        """The component types the record holds."""
        with self.lock:
            return frozenset(self._record.entity_types)

    @cached_property
    def _network(self) -> pypsa.Network:
        with self.lock:
            return _ported_network(self._port_labels())

    @cached_property
    def _known(self) -> list[str]:
        return [ctype for ctype in self.components if _is_registry_type(ctype)]

    @cached_property
    def _custom(self) -> dict[str, dict[str, str]]:
        meta = self._record.schema.meta.get("pypsa") or {}
        custom = meta.get("custom_attributes") or {}
        return {ctype: dict(custom.get(ctype) or {}) for ctype in self._known}

    @cached_property
    def _ports(self) -> dict[str, dict[str, tuple[str, str]]]:
        network = self._network
        return {ctype: port_columns(network.components[ctype]) for ctype in self._known}

    @cached_property
    def _defaults(self) -> dict[str, pd.DataFrame]:
        network = self._network
        return {ctype: network.components[ctype].defaults for ctype in self._known}

    @cached_property
    def _columns(self) -> dict[str, list[_Column]]:
        network = self._network
        return {
            ctype: _type_columns(network, ctype, self._custom[ctype])
            for ctype in self._known
        }

    @cached_property
    def connected(self) -> frozenset[str]:
        """The component types the record holds connection rows for."""
        with self.lock:
            return self._connected_types()

    @cached_property
    def outputs(self) -> frozenset[str]:
        """The pypsa output attributes the record holds a frame for."""
        return frozenset(
            col.pypsa
            for columns in self._columns.values()
            for col in columns
            if col.output and col.record in self._record.outputs
        )

    @cached_property
    def snapshot_count(self) -> int:
        """How many snapshots the record's axis holds."""
        with self.lock:
            return self._snapshot_count()

    @cached_property
    def snapshot_is_timestamp(self) -> bool:
        """Whether the snapshot axis holds timestamps, not an Int64 positional index."""
        return isinstance(self._record.schema.dimensions["timestep"].dtype, nw.Datetime)

    def static_view(self, component: str) -> str:
        """The `static_<component>` view name, the component's whole static frame.

        Raises `ComponentNotFoundError` when the record holds no such component.
        """
        view = f"static_{component}"
        if component not in self.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        with self.lock:
            if view not in self._views:
                self._create(view, self._static_sql(component))
        return view

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        """The manifest's declared input-attribute specs for `component`.

        `{}` for a type the manifest does not declare, since a catalog build asks every
        component type in turn. Port stems are expanded to one entry per pypsa column
        (`efficiency`, `efficiency2`, ...), and connection-addressed attributes that do
        not vary in time (`bus0`, ...) are left out, as no view serves them as a value.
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
                    "description": grant.description or None,
                    "time_varying": varying,
                    "connection": connection,
                }
        return specs

    def component_description(self, component: str) -> str | None:
        """The record's description of the `component` type, `None` when absent."""
        type_spec = self._record.schema.types.get(component)
        return (type_spec.description or None) if type_spec is not None else None

    def static_columns(self, component: str) -> dict[str, str]:
        """`component`'s static frame, column name to DuckDB type.

        Bookkeeping columns (`name`, `scenario`, `order_key`) are excluded. Raises
        `ComponentNotFoundError` like `static_view()`.
        """
        columns = self._view_types(self.static_view(component))
        return {
            name: dtype
            for name, dtype in columns.items()
            if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
        }

    def view_columns(self, view: str) -> list[str]:
        """The column names of `view`, read from the catalog."""
        return list(self._view_types(view))

    def _view_types(self, view: str) -> dict[str, str]:
        with self.lock:
            relation = self.con.table(view)
            return {
                name: str(dtype)
                for name, dtype in zip(relation.columns, relation.types, strict=True)
            }

    def connections_view(self, component: str) -> str:
        """The `conn_<component>` view name, the component's connection rows.

        Raises `ComponentNotFoundError` when the record holds no connection
        rows for such a component.
        """
        view = f"conn_{component}"
        if component not in self.connected:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        with self.lock:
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

    def output_view(self, attribute: str) -> str:
        """The `output_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such output attribute, rather than
        an error, since an absent output means every value is 0.
        """
        return self._long_view("output", attribute)

    def attribute_view(self, attribute: str) -> str:
        """The `input_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such input attribute.
        """
        return self._long_view("input", attribute)

    @property
    def snapshot_axis(self) -> str:
        """The `dim_snapshot` view name, the record's whole snapshot axis.

        One column, `snapshot`. Created lazily like the others.
        """
        view = "dim_snapshot"
        with self.lock:
            if view not in self._views:
                relation = cast(
                    "DuckDBPyRelation", self._record.dims["timestep"].to_native()
                )
                with corrupt("the snapshot axis"):
                    relation.project("timestep AS snapshot").create_view(view)
                self._views.add(view)
        return view

    @property
    def snapshot_weightings(self) -> str:
        """The `snapshot_weightings` view name.

        Columns `period`, `snapshot`, `objective`, `generators`, `stores`, one
        row per snapshot. `period` is NULL on a single-period record.
        """
        view = "snapshot_weightings"
        with self.lock:
            if view not in self._views:
                relation = self._record.dims["timestep"]
                raw = self._frame(f"{_INTERNAL_PREFIX}timestep", relation)
                multi_period = (
                    "period" in self._record.schema.dimensions["timestep"].within
                )
                period = "CAST(period AS BIGINT)" if multi_period else "NULL::BIGINT"
                weights = ", ".join(
                    f"CAST({col} AS DOUBLE) AS {col}" for col in _WEIGHTINGS
                )
                snapshot = (
                    f"CAST(timestep AS {self._null_types['snapshot']}) AS snapshot"
                )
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
        with self.lock:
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
        with self.lock:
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
        with self.lock:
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
        with self.lock:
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
        with self.lock:
            return self._read_meta()

    def _read_meta(self) -> RecordMeta:
        record = self._record
        attributes = (record.schema.meta.get("pypsa") or {}).get("attributes") or {}
        periods: tuple[PeriodWeighting, ...] = ()
        if "period" in record.dims:
            rows = self._read(
                f'SELECT period, objective, years FROM "{self.period_weightings}" '  # noqa: S608
                "ORDER BY period"
            ).itertuples(index=False)
            periods = tuple(
                PeriodWeighting(int(p), float(o), float(y)) for p, o, y in rows
            )
        scenarios: tuple[ScenarioWeight, ...] = ()
        if "scenario" in record.dims:
            rows = self._read(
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

    # -- internals ----------------------------------------------------------

    def _pypsa_column(self, component: str, record: str) -> str:
        """The pypsa column an entity-addressed record attribute is."""
        return str(self._custom[component].get(record, pypsa_name(component, record)))

    def _read(self, sql: str) -> pd.DataFrame:
        """`sql` on the shared connection, for the facts the views themselves need."""
        try:
            return cast("pd.DataFrame", self.con.execute(sql).fetchdf())
        except Exception as exc:
            msg = "the record could not be queried"
            raise RecordReadError(msg) from exc

    def _create(self, view: str, sql: str) -> None:
        with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} view"):
            self.con.execute(f"CREATE OR REPLACE VIEW {_quoted(view)} AS {sql}")
        self._views.add(view)

    def _frame(
        self, view: str, relation: object, select: str = "SELECT *", tail: str = ""
    ) -> str:
        """The quoted internal view `view` over a record frame, made once.

        A frame without a timestep column scales with the entities, not the
        snapshots, so it is copied into a table: DuckDB would otherwise
        re-bind the record's relation tree at every reference, which costs a
        statistics query most of its time.
        """
        if view not in self._internal:
            native = cast("DuckDBPyRelation", cast("Any", relation).to_native())
            raw = f"{view}_raw"
            with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} frame"):
                if "timestep" in native.columns:
                    native.create_view(raw)
                else:
                    native.create(raw)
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
            raise RecordReadError(msg)
        view = f"{prefix}_{attribute}"
        with self.lock:
            if view not in self._views:
                self._build_long_view(view, prefix, attribute)
        return view

    def _build_long_view(self, view: str, prefix: str, attribute: str) -> None:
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

    @property
    def _null_types(self) -> dict[str, str]:
        return {
            "bus": "VARCHAR",
            "snapshot": "TIMESTAMP" if self.snapshot_is_timestamp else "BIGINT",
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
