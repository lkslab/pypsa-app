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

import pypsa
from pypsa.components.types import all_components
from pypsa.descriptors import _update_ports_component_attrs

from recordstats.errors import (
    ComponentNotFoundError,
    CorruptRecordError,
    RecordReadError,
)
from recordstats.record import corrupt, port_columns, record_name

if TYPE_CHECKING:
    import pandas as pd
    from datarecord import AttributeSpec, PropertySpec, Record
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


# Columns of every long input/output view, one row per attribute value that
# differs from its default.
LONG_COLUMNS = (
    "name",
    "bus",
    "snapshot",
    "period",
    "scenario",
    "attribute",
    "breakpoint",
    "value",
)

# The member name is the table's index rather than a column of it.
NAME_COLUMN = "name"

# How a view files a row, not attributes of the component.
BOOKKEEPING_COLUMNS = frozenset({"scenario", "order_key"})

# Prefix keeping internal view names clear of the public ones.
_INTERNAL_PREFIX = "_rec_"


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
    """One pypsa column of a component type, and where the record keeps it."""

    pypsa: str
    record: str
    # None for a column that is no per-port attribute.
    port: int | None
    output: bool


# The record dimension that owns each type outside the `entity` dimension.
_OWN_DIMENSION = {
    "Bus": "bus",
    "Carrier": "carrier",
    "GlobalConstraint": "global_constraint",
    "LineType": "line_type",
    "SubNetwork": "sub_network",
    "TransformerType": "transformer_type",
}

# Dimensions an attribute may vary over besides the one that owns it.
_AXES = frozenset({"scenario", "snapshot"})


@cache
def _ported_network(labels: tuple[str, ...]) -> pypsa.Network:
    """An empty network whose Link/Process carry a port for every one of `labels`.

    `labels` are port numbers, `'2'` for `bus2`. Mirrors pypsa's reader expansion
    (`bus2`, `p2`, ...). Cached, never mutate it.
    """
    n = pypsa.Network()
    wanted = [f"bus{label}" for label in labels if int(label) > 1]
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
        record, port = ports.get(pcol) or record_name(ctype, pcol)
        output = str(c.defaults.loc[pcol, "status"]).startswith("Output")
        columns.append(_Column(pcol, record, port, output))
    registry = set(c.defaults.index)
    columns.extend(
        _Column(pcol, record, None, output=False)
        for record, pcol in custom.items()
        if pcol not in registry
    )
    return columns


def _attribute_owner(spec: AttributeSpec) -> str | None:
    """The one dimension `spec` is declared over beyond scenario and snapshot."""
    owners = set(spec.dims) - _AXES
    return next(iter(owners)) if len(owners) == 1 else None


def _is_registry_type(ctype: str) -> bool:
    """Whether pypsa's component registry knows `ctype`."""
    return ctype in {ct.name for ct in all_components.values()}


_DUCKDB_TYPES = {
    "bool": "BOOLEAN",
    "datetime": "TIMESTAMP",
    "float": "DOUBLE",
    "int": "BIGINT",
}


def _duckdb_type(dtype: object) -> str:
    """A schema dtype name (`float`, `int`, `bool`, `datetime`, `str`) as DuckDB's."""
    return _DUCKDB_TYPES.get(str(dtype), "VARCHAR")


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
        """The component types the record holds, own-dimension types included."""
        with self.lock, corrupt("its entities"):
            rows = self._record.properties["entity"].project("ctype").distinct()
            found = {str(row[0]) for row in rows.fetchall()}
            for ctype, dim in _OWN_DIMENSION.items():
                if self._record.properties[dim].limit(1).fetchall():
                    found.add(ctype)
            return frozenset(found)

    @cached_property
    def _network(self) -> pypsa.Network:
        with self.lock:
            return _ported_network(self._port_labels())

    @cached_property
    def _known(self) -> list[str]:
        return [ctype for ctype in self.components if _is_registry_type(ctype)]

    @cached_property
    def _custom(self) -> dict[str, dict[str, str]]:
        custom = self._record.schema.meta.get("custom_columns") or {}
        # A custom column keeps its own name in the record.
        return {ctype: {c: c for c in custom.get(ctype) or ()} for ctype in self._known}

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
        """The pypsa output attributes the record holds rows for."""
        with self.lock:
            found: set[str] = set()
            for ctype, columns in self._columns.items():
                for col in columns:
                    if (
                        col.output
                        and self._holds(ctype, col.record)
                        and self._has_rows(col.record, col.port, [ctype])
                    ):
                        found.add(col.pypsa)
            return frozenset(found)

    @cached_property
    def snapshot_count(self) -> int:
        """How many snapshots the record's axis holds."""
        with self.lock:
            return self._snapshot_count()

    @cached_property
    def snapshot_is_timestamp(self) -> bool:
        """Whether the snapshot axis holds timestamps, not an Int64 positional index."""
        dimensions = self._record.schema.dimensions
        axis = "timestep" if self.multi_period else "snapshot"
        return str(dimensions[axis].dtype) == "datetime"

    @cached_property
    def multi_period(self) -> bool:
        """Whether the snapshot dimension is declared over `period`."""
        over = self._record.schema.dimensions["snapshot"].over
        return "period" in (over or {})

    @cached_property
    def _stochastic(self) -> bool:
        with corrupt("its scenarios"):
            return bool(self._record.dimensions["scenario"].limit(1).fetchall())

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
        """The record's input-attribute specs for `component`, `{}` if it holds none."""
        if component not in self.components or component not in self._columns:
            return {}
        specs: dict[str, SourceSpec] = {}
        for col in self._columns[component]:
            if col.output or not self._holds(component, col.record):
                continue
            spec = self._record.schema.attributes[col.record]
            connection = "connection" in spec.dims
            varying = "snapshot" in spec.dims
            if connection and not varying:
                continue
            specs[col.pypsa] = {
                "dtype": "DOUBLE" if varying else _duckdb_type(spec.dtype),
                "default": self._default(spec, component),
                "unit": spec.unit,
                "description": spec.description
                or self._registry_description(component, col.pypsa),
                "time_varying": varying,
                "connection": connection,
            }
        owner = self._owner(component)
        if owner != "entity":
            # An own dimension's custom columns are properties the registry lacks.
            for column, prop in self._record.schema.properties[owner].items():
                if column not in self._defaults[component].index:
                    specs.setdefault(
                        column,
                        {
                            "dtype": _duckdb_type(prop.dtype),
                            "default": None,
                            "unit": prop.unit,
                            "description": prop.description or None,
                            "time_varying": False,
                            "connection": False,
                        },
                    )
        return specs

    def component_description(self, component: str) -> str | None:
        """pypsa's description of the `component` type, `None` when absent."""
        if not _is_registry_type(component):
            return None
        return pypsa.components.types.get(component).description or None

    def _registry_description(self, component: str, column: str) -> str | None:
        """pypsa's description of `component`'s `column`, `None` when absent."""
        defaults = self._defaults[component]
        if column not in defaults.index or "description" not in defaults.columns:
            return None
        text = defaults.loc[column, "description"]
        return text if isinstance(text, str) and text else None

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
                # A branch has a `bus0`, a one-port type attaches at its one bus.
                branch = "bus0" in self._defaults[component].index
                role = (
                    "CASE c.connection.port WHEN 0 THEN 'input' ELSE 'output' END"
                    if branch
                    else "'attached'"
                )
                sql = (
                    "SELECT c.connection.entity AS name, c.bus AS bus, "  # noqa: S608
                    f"{role} AS role, "
                    "CAST(c.connection.port AS INTEGER) AS order_key "
                    f"FROM {self._connections()} c "
                    f"JOIN {self._entities()} e ON e.entity = c.connection.entity "
                    f"WHERE e.ctype = {_literal(component)}"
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
                relation = self._record.dimensions["snapshot"]
                with corrupt("the snapshot axis"):
                    relation.project(self._timestep_sql()).create_view(view)
                self._views.add(view)
        return view

    def _timestep_sql(self) -> str:
        """The `snapshot` column of the axis, unpacked when multi-period."""
        return "snapshot.timestep AS snapshot" if self.multi_period else "snapshot"

    @property
    def snapshot_weightings(self) -> str:
        """The `snapshot_weightings` view name.

        Columns `period`, `snapshot`, `objective`, `generators`, `stores`, one
        row per snapshot. `period` is NULL on a single-period record.
        """
        view = "snapshot_weightings"
        with self.lock:
            if view not in self._views:
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}snapshot",
                    self._record.dimensions["snapshot"],
                    "SELECT snapshot",
                )
                period = (
                    "CAST(a.snapshot.period AS BIGINT)"
                    if self.multi_period
                    else "NULL::BIGINT"
                )
                timestep = "a.snapshot.timestep" if self.multi_period else "a.snapshot"
                joins, weights = [], []
                for column in _WEIGHTINGS:
                    attribute = f"snapshot_weighting_{column}"
                    raw = self._frame(
                        f"{_INTERNAL_PREFIX}{attribute}",
                        self._record.attributes[attribute],
                        "SELECT snapshot, value",
                    )
                    joins.append(
                        f"LEFT JOIN {raw} {column} ON {column}.snapshot = a.snapshot"
                    )
                    default = self._record.schema.attributes[attribute].default
                    # The record omits no weighting row, so this is only a guard.
                    fallback = 1.0 if default is None else default
                    weights.append(
                        f"CAST(COALESCE({column}.value, {_literal(fallback)}) "
                        f"AS DOUBLE) AS {column}"
                    )
                snapshot = (
                    f"CAST({timestep} AS {self._null_types['snapshot']}) AS snapshot"
                )
                self._create(
                    view,
                    f"SELECT {period} AS period, {snapshot}, {', '.join(weights)} "  # noqa: S608
                    f"FROM {axis} a {' '.join(joins)}",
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
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}period",
                    self._record.dimensions["period"],
                    "SELECT period",
                )
                objective = self._frame(
                    f"{_INTERNAL_PREFIX}period_weighting_objective",
                    self._record.attributes["period_weighting_objective"],
                    "SELECT period, value",
                )
                years = self._frame(
                    f"{_INTERNAL_PREFIX}period_weighting_years",
                    self._record.attributes["period_weighting_years"],
                    "SELECT period, value",
                )
                self._create(
                    view,
                    "SELECT CAST(a.period AS BIGINT) AS period, "  # noqa: S608
                    "CAST(o.value AS DOUBLE) AS objective, "
                    "CAST(y.value AS DOUBLE) AS years "
                    f"FROM {axis} a LEFT JOIN {objective} o ON o.period = a.period "
                    f"LEFT JOIN {years} y ON y.period = a.period",
                )
        return view

    @property
    def scenario_weightings(self) -> str:
        """The `scenario_weightings` view name: `scenario`, `weight`.

        The weight is the `scenario_weight` attribute over the `scenario`
        dimension. Empty on a deterministic record.
        """
        view = "scenario_weightings"
        with self.lock:
            if view not in self._views:
                axis = self._frame(
                    f"{_INTERNAL_PREFIX}scenario",
                    self._record.dimensions["scenario"],
                    "SELECT scenario",
                )
                weights = self._frame(
                    f"{_INTERNAL_PREFIX}scenario_weight",
                    self._record.attributes["scenario_weight"],
                    "SELECT scenario, value",
                )
                self._create(
                    view,
                    "SELECT CAST(a.scenario AS VARCHAR) AS scenario, "  # noqa: S608
                    "CAST(w.value AS DOUBLE) AS weight "
                    f"FROM {axis} a LEFT JOIN {weights} w ON w.scenario = a.scenario",
                )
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
                meta = self._record.schema.meta.get("meta") or {}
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
        attributes = record.schema.meta.get("attributes") or {}
        periods: tuple[PeriodWeighting, ...] = ()
        if self.multi_period:
            rows = self._read(
                f'SELECT period, objective, years FROM "{self.period_weightings}" '  # noqa: S608
                "ORDER BY period"
            ).itertuples(index=False)
            periods = tuple(
                PeriodWeighting(int(p), float(o), float(y)) for p, o, y in rows
            )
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
            multi_period=self.multi_period,
        )

    # -- internals ----------------------------------------------------------

    def _owner(self, component: str) -> str:
        """The dimension whose members `component`'s rows are: `entity` or its own."""
        return _OWN_DIMENSION.get(component, "entity")

    def _holds(self, component: str, record: str) -> bool:
        """Whether the record declares attribute `record` over `component`'s members."""
        spec = self._record.schema.attributes.get(record)
        owner = None if spec is None else _attribute_owner(spec)
        # A port is an entity's, so connection attributes belong to entity types.
        return {"connection": "entity"}.get(owner or "", owner) == self._owner(
            component
        )

    def _default(self, spec: AttributeSpec | PropertySpec, component: str) -> Any:
        """The spec's default for `component`, `default_by` over the plain default."""
        by_type = spec.default_by.get("entity.ctype") or {}
        return by_type.get(component, spec.default)

    def _entities(self) -> str:
        """The internal view of the `entity` properties, with the dimension's order."""
        return self._frame(
            f"{_INTERNAL_PREFIX}entity",
            self._record.properties["entity"],
            "SELECT *, row_number() OVER () AS _member_order",
        )

    def _connections(self) -> str:
        """The internal view of the `connection` properties: `connection`, `bus`."""
        return self._frame(
            f"{_INTERNAL_PREFIX}connection", self._record.properties["connection"]
        )

    def _attribute_frame(self, record: str) -> str:
        """The internal view of attribute `record`'s long relation."""
        return self._frame(
            f"{_INTERNAL_PREFIX}at_{record}", self._record.attributes[record]
        )

    def _port_labels(self) -> tuple[str, ...]:
        with corrupt("its ports"):
            rows = (
                self._record.properties["connection"]
                .project("connection.port AS port")
                .distinct()
                .order("port")
                .fetchall()
            )
        return tuple(str(row[0]) for row in rows if row[0] is not None) or ("0",)

    def _connected_types(self) -> frozenset[str]:
        with corrupt("its connections"):
            rows = self.con.execute(
                f"SELECT DISTINCT e.ctype FROM {self._connections()} c "  # noqa: S608
                f"JOIN {self._entities()} e ON e.entity = c.connection.entity"
            ).fetchall()
        return frozenset(str(row[0]) for row in rows) & self.components

    def close(self) -> None:
        """Close the record's workspace, and with it the shared connection."""
        self._record.workspace.close()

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
            native = cast("DuckDBPyRelation", relation)
            raw = f"{view}_raw"
            with corrupt(f"the {view.removeprefix(_INTERNAL_PREFIX)} frame"):
                if "snapshot" in native.columns:
                    native.create_view(raw)
                else:
                    native.create(raw)
                self.con.execute(
                    f"CREATE OR REPLACE VIEW {_quoted(view)} AS "
                    f"{select} FROM {_quoted(raw)} {tail}"
                )
            self._internal.add(view)
        return _quoted(view)

    def _snapshot_count(self) -> int:
        relation = self._record.dimensions["snapshot"]
        with corrupt("the snapshot axis"):
            rows = relation.aggregate("count(*) AS n").fetchall()
        return int(rows[0][0]) if rows else 0

    def _static_sql(self, component: str) -> str:
        """The `static_<component>` select: members, properties and attributes."""
        schema = self._record.schema
        owner = self._owner(component)
        members = (
            self._entities()
            if owner == "entity"
            else self._frame(
                f"{_INTERNAL_PREFIX}own_{owner}",
                self._record.properties[owner],
                "SELECT *, row_number() OVER () AS _member_order",
            )
        )
        defaults = self._defaults[component]
        wanted = set(defaults.index) | set(self._custom[component])
        if owner != "entity":
            # An own dimension keeps its custom columns as properties, unlisted.
            wanted |= set(schema.properties[owner])
        present = set(self.con.table(members.strip('"')).columns)
        where = f"WHERE t0.ctype = {_literal(component)}" if owner == "entity" else ""
        fan = f"CROSS JOIN {self._scenarios()} s" if self._stochastic else ""
        scenario_column = "s.scenario" if self._stochastic else "NULL::VARCHAR"
        base = (
            f"SELECT t0.*, {scenario_column} AS scenario FROM {members} t0 {fan} "  # noqa: S608
            f"{where}"
        )
        cells: dict[str, str] = {}
        for column in present - {owner, "ctype", "_member_order"}:
            if column not in wanted:
                continue
            value = f"t.{_quoted(column)}"
            prop = schema.properties[owner].get(column)
            default = self._default(prop, component) if prop is not None else None
            if default is None and column == "carrier" and "carrier" in defaults.index:
                default = defaults.loc["carrier", "default"]
            if default is not None:
                value = f"COALESCE({value}, {_literal(default)})"
            cells[column] = f"{value} AS {_quoted(column)}"
        joins = []
        for i, (pcol, spec) in enumerate(self._static_attributes(component)):
            frame = self._attribute_frame(pcol)
            on = f"a{i}.{_quoted(owner)} = t.{_quoted(owner)}"
            if "scenario" in spec.dims:
                on += f" AND (a{i}.scenario IS NULL OR a{i}.scenario = t.scenario)"
            joins.append(f"LEFT JOIN {frame} a{i} ON {on}")
            value = f"CAST(a{i}.value AS {_duckdb_type(spec.dtype)})"
            default = self._default(spec, component)
            if default is not None:
                value = f"COALESCE({value}, {_literal(default)})"
            cells[pcol] = f"{value} AS {_quoted(pcol)}"
        # Registry order, then custom columns, `carrier` last: stable across runs.
        order = [
            c
            for c in (*defaults.index, *self._custom[component], *sorted(wanted))
            if c != "carrier"
        ]
        order = [c for c in dict.fromkeys(order) if c in cells]
        select = [f"t.{_quoted(owner)} AS name"]
        select += [cells[c] for c in (*order, "carrier") if c in cells]
        if self._stochastic:
            select.append("t.scenario AS scenario")
        # Keeps the record's own member order, which a join would not.
        return (
            f"SELECT {', '.join(select)} FROM ({base}) t {' '.join(joins)} "  # noqa: S608
            "ORDER BY t._member_order, t.scenario"
        )

    def _scenarios(self) -> str:
        return self._frame(
            f"{_INTERNAL_PREFIX}scenario_dim", self._record.dimensions["scenario"]
        )

    def _static_attributes(self, component: str) -> list[tuple[str, AttributeSpec]]:
        """The input attributes `component` holds once per member, not per snapshot."""
        found = []
        for col in self._columns[component]:
            if (
                col.output
                or col.port is not None
                or not self._holds(component, col.record)
            ):
                continue
            spec = self._record.schema.attributes[col.record]
            if "snapshot" in spec.dims or "connection" in spec.dims:
                continue
            found.append((col.pypsa, spec))
        return found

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
        # (record attribute, port) address to the types it holds `attribute` for.
        addresses: dict[tuple[str, int | None], list[str]] = {}
        for ctype, columns in self._columns.items():
            for col in columns:
                if (
                    col.pypsa == attribute
                    and col.output == output
                    and self._holds(ctype, col.record)
                ):
                    addresses.setdefault((col.record, col.port), []).append(ctype)
        parts = [
            self._long_part(attribute, record, port, types)
            for (record, port), types in addresses.items()
        ] or [self._empty_long(attribute)]
        self._create(view, " UNION ALL ".join(parts))

    def _has_rows(self, record: str, port: int | None, types: list[str]) -> bool:
        """Whether attribute `record` has a row at `port` for any of `types`."""
        part = self._long_part(record, record, port, types)
        with corrupt(f"the {record} frame"):
            return bool(self.con.execute(f"SELECT 1 FROM ({part}) LIMIT 1").fetchall())  # noqa: S608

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
        self, attribute: str, record: str, port: int | None, types: list[str]
    ) -> str:
        """One select of a long view: `record`'s rows of `types`, as `LONG_COLUMNS`."""
        nulls = self._null_types
        spec = self._record.schema.attributes[record]
        owner = _attribute_owner(spec)
        if owner is None:
            msg = f"Attribute '{record}' is not declared over one dimension"
            raise CorruptRecordError(msg)
        frame = self._attribute_frame(record)
        present = set(self.con.table(frame.strip('"')).columns)
        joins = ""
        name = f"t.{_quoted(owner)}"
        bus = "CAST(NULL AS VARCHAR)"
        if owner == "connection":
            name = "t.connection.entity"
            bus = "c.bus"
            joins = (
                f" JOIN {self._connections()} c ON c.connection = t.connection"
                f" JOIN {self._entities()} e ON e.entity = t.connection.entity "
                f"AND e.ctype IN ({', '.join(_literal(t) for t in types)})"
            )
            if port is not None:
                joins += f" AND t.connection.port = {port}"
        elif owner == "entity":
            joins = (
                f" JOIN {self._entities()} e ON e.entity = t.entity "
                f"AND e.ctype IN ({', '.join(_literal(t) for t in types)})"
            )

        def column(source: str, target: str) -> str:
            if source in present:
                return f"CAST(t.{source} AS {nulls[target]}) AS {target}"
            return f"CAST(NULL AS {nulls[target]}) AS {target}"

        if self.multi_period and "snapshot" in present:
            snapshot = f"CAST(t.snapshot.timestep AS {nulls['snapshot']}) AS snapshot"
            period = "CAST(t.snapshot.period AS BIGINT) AS period"
        else:
            snapshot = column("snapshot", "snapshot")
            period = column("period", "period")
        select = [
            f"{name} AS name",
            f"{bus} AS bus",
            snapshot,
            period,
            column("scenario", "scenario"),
            f"CAST({_literal(attribute)} AS VARCHAR) AS attribute",
            column("breakpoint", "breakpoint"),
            "TRY_CAST(t.value AS DOUBLE) AS value",
        ]
        return f"SELECT {', '.join(select)} FROM {frame} t{joins}"  # noqa: S608
