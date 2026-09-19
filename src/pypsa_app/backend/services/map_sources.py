"""The map lens' source catalog: which columns a component type can be sized/colored by.

Pure metadata, built from the record's manifest (`RecordSQL.attribute_specs`,
`RecordSQL.static_columns`) and pypsa's own component-attrs registry
(`pypsa.components.types.get`, read for its static metadata only - never a
`pypsa.Network` built from the record). A "source" is one column a map layer
can bind to: a fixed capacity/flow statistic (still served by `map_metrics`/
`map_frames`), a static or manifest-declared input attribute, or a numeric
output attribute the record actually holds.

`resolve_source` and `source_aggregation` back `network_source_values`, which
fetches one source's actual per-member (and, for a time-varying source,
per-step) data for a component type - the map lens' size/color layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import pandas as pd
import pypsa

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services import map_time
from pypsa_app.backend.services.map_metrics import RESULT_OUTPUTS, UNITS
from pypsa_app.backend.services.map_time import (
    MapFrameSteps,
    MapHorizon,
    Step,
    Window,
    bucketed_axis,
    steps_metadata,
)
from pypsa_app.backend.services.record import ComponentNotFoundError, record_sql
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL, SourceSpec

# The map's node type and its three branch types, the only ones the map lens
# renders.
MAP_COMPONENTS = ("Bus", "Line", "Link", "Transformer")

# DuckDB numeric type families. Whitelisted rather than blacklisted (a custom
# static column can carry any DuckDB type the writer chose, e.g. DATE or
# LIST): anything not named here reads as categorical, never MIN-scanned.
# Parameterised forms (`DECIMAL(18,3)`) are matched on their base name.
_NUMERIC_DUCKDB_TYPES = frozenset(
    {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "REAL",
        "DECIMAL",
        "NUMERIC",
    }
)

# Aggregating a time-varying source by sum rather than mean: only energy
# (MWh) is extensive over time. Power (MW/MVar/MVA) is intensive - it means,
# matching the `flow` statistic - and everything else (prices, ratios,
# angles) means too.
_SUM_UNITS = frozenset({"MWh"})

# The manifest's own name for a component's port-topology column (`bus0`/
# `bus1`/... folded into one `bus` column by the record's connection schema).
# It identifies where a member connects, never a source of data to size or
# color by.
_TOPOLOGY_ATTRIBUTE = "bus"

# The registry's own name for whether a row is an input or an output attribute.
_OUTPUT_STATUS = "Output"


class SourceEntry(TypedDict):
    """One selectable source, catalog metadata only - no values."""

    name: str
    location: Literal["statistic", "static", "input", "output"]
    unit: str | None
    default: float | str | bool | None
    dtype: Literal["numeric", "categorical"]
    signed: bool
    time_varying: bool
    aggregation: Literal["sum", "mean"] | None
    needs_results: bool


class MapSources(TypedDict):
    """The whole catalog for one record: fixed statistics plus per-type columns."""

    has_results: bool
    statistics: dict[str, list[SourceEntry]]
    columns: dict[str, list[SourceEntry]]


class UnknownSourceError(DomainError):
    """No such source column exists for a component type."""

    status_code = 404


@dataclass(frozen=True)
class ResolvedSource:
    """Where one column's data lives, for the values service to read it.

    `location` names which record door to use: `"static"` for a column of the
    component's own static frame, `"input"` for a manifest attribute that only
    lives in the long `input_<name>` view, `"output"` for a numeric output
    attribute. Statistics never resolve here - their values keep coming from
    `map_metrics`/`map_frames`.
    """

    location: Literal["static", "input", "output"]
    dtype: Literal["numeric", "categorical"]
    unit: str | None
    default: float | str | bool | None
    time_varying: bool
    connection: bool


def source_aggregation(unit: str | None) -> Literal["sum", "mean"]:
    """How a time-varying numeric source collapses over a window.

    Energy sums; power and everything else (prices, ratios, angles) means.
    """
    return "sum" if unit in _SUM_UNITS else "mean"


def _duckdb_kind(dtype: str) -> Literal["numeric", "categorical"]:
    base = dtype.split("(", maxsplit=1)[0].upper()
    return "numeric" if base in _NUMERIC_DUCKDB_TYPES else "categorical"


def _quote_identifier(name: str) -> str:
    """`name` as a double-quoted DuckDB identifier, embedded quotes doubled.

    The only safe way to interpolate a name the record door did not itself
    generate (a custom static column can be any string an uploaded network's
    author chose) into a SQL string.
    """
    return '"' + name.replace('"', '""') + '"'


def _registry_kind(dtype: Any) -> Literal["numeric", "categorical"]:
    if pd.api.types.is_bool_dtype(dtype):
        return "categorical"
    if pd.api.types.is_numeric_dtype(dtype):
        return "numeric"
    return "categorical"


def _is_negative(value: Any) -> bool:
    """Whether `value` reads as a negative number, `False` for anything else."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return not pd.isna(number) and number < 0


@dataclass(frozen=True)
class _RegistryAttr:
    unit: str | None
    default: Any
    varying: bool


def _numeric_registry_outputs(component: str) -> dict[str, _RegistryAttr]:
    """`component`'s numeric Output attributes, straight from the pypsa registry.

    Metadata only (`pypsa.components.types.get`) - no network, no data.
    """
    defaults = pypsa.components.types.get(component).defaults
    outputs = defaults[defaults["status"] == _OUTPUT_STATUS]
    result: dict[str, _RegistryAttr] = {}
    for name, row in outputs.iterrows():
        if _registry_kind(row["dtype"]) != "numeric":
            continue
        unit = row["unit"]
        result[str(name)] = _RegistryAttr(
            unit=unit if isinstance(unit, str) and unit else None,
            default=row["default"],
            varying=bool(row["varying"]),
        )
    return result


def _static_mins(
    sql: RecordSQL, component: str, columns: list[str]
) -> dict[str, float | None]:
    """`MIN(column)` for every static `columns`, one query for the whole component.

    `columns` are the record's own reported column names
    (`RecordSQL.static_columns`/`attribute_specs`) - never request input, but a
    custom static column can still be any string an uploaded network's author
    chose, so every name is quoted as a DuckDB identifier before it reaches
    the query, both as the `MIN(...)` argument and its alias.
    """
    if not columns:
        return {}
    view = sql.static(component)
    quoted = {column: _quote_identifier(column) for column in columns}
    select = ", ".join(f"MIN({quoted[c]}) AS {quoted[c]}" for c in columns)
    frame = sql.query(f"SELECT {select} FROM {view}")  # noqa: S608
    # An ungrouped aggregate always returns exactly one row, even over zero
    # input rows (every MIN reads as NULL then).
    row = frame.iloc[0]
    return {column: row[column] for column in columns}


def _long_min(sql: RecordSQL, view: str, names_view: str) -> float | None:
    """`MIN(value)` of `view`, restricted to the member names in `names_view`.

    Both are `RecordSQL`'s own view names - the long view (`input_<attr>`/
    `output_<attr>`) holds rows for every type declaring that attribute, so the
    restriction to one component's own names keeps the scan meaningful (and,
    per parquet zone maps, cheap) instead of answering for the wrong type.
    """
    query = (
        f"SELECT MIN(value) AS value FROM {view} "  # noqa: S608
        f"WHERE name IN (SELECT name FROM {names_view})"
    )
    frame = sql.query(query)
    # An ungrouped aggregate always returns exactly one row.
    value = frame.iloc[0]["value"]
    return None if pd.isna(value) else float(value)


def resolve_source(sql: RecordSQL, component: str, source: str) -> ResolvedSource:
    """Where `source` lives for `component`, raising `UnknownSourceError` otherwise.

    Never resolves a statistic - those are `map_metrics`/`map_frames`' own
    values, not a column the record door can hand back by name.
    """
    if component not in MAP_COMPONENTS or component not in sql.components:
        msg = f"Component '{component}' has no map sources"
        raise UnknownSourceError(msg)

    if source != _TOPOLOGY_ATTRIBUTE:
        specs = sql.attribute_specs(component)
        spec = specs.get(source)
        if spec is not None:
            kind = _duckdb_kind(spec["dtype"])
            # Defensive: `attribute_specs` reports every varying attribute as
            # `DOUBLE` (its long view always casts `value` to DOUBLE), so a
            # non-numeric time-varying spec never actually reaches here today.
            if not (spec["time_varying"] and kind != "numeric"):
                default = (
                    clean_float(spec["default"])
                    if kind == "numeric"
                    else spec["default"]
                )
                return ResolvedSource(
                    location="input" if spec["time_varying"] else "static",
                    dtype=kind,
                    unit=spec["unit"],
                    default=default,
                    time_varying=spec["time_varying"],
                    connection=spec["connection"],
                )

        static_columns = sql.static_columns(component)
        if source in static_columns:
            return ResolvedSource(
                location="static",
                dtype=_duckdb_kind(static_columns[source]),
                unit=None,
                default=None,
                time_varying=False,
                connection=False,
            )

        outputs = _numeric_registry_outputs(component)
        attr = outputs.get(source)
        if attr is not None and source in sql.outputs:
            return ResolvedSource(
                location="output",
                dtype="numeric",
                unit=attr.unit,
                default=clean_float(attr.default),
                time_varying=attr.varying,
                connection=False,
            )

    msg = f"'{source}' is not a source of '{component}'"
    raise UnknownSourceError(msg)


def _stat_entry(
    name: str,
    unit: str,
    *,
    signed: bool,
    time_varying: bool,
    aggregation: Literal["sum", "mean"] | None,
    needs_results: bool,
) -> SourceEntry:
    return SourceEntry(
        name=name,
        location="statistic",
        unit=unit,
        default=None,
        dtype="numeric",
        signed=signed,
        time_varying=time_varying,
        aggregation=aggregation,
        needs_results=needs_results,
    )


# Fixed, record-independent. Order is the catalog's own display order.
_BUS_STATISTICS: list[SourceEntry] = [
    _stat_entry(
        "installed_capacity",
        UNITS["installed_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=False,
    ),
    _stat_entry(
        "optimal_capacity",
        UNITS["optimal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=True,
    ),
    _stat_entry(
        "expanded_capacity",
        UNITS["expanded_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=True,
    ),
    _stat_entry(
        "capex",
        UNITS["capex"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=True,
    ),
    _stat_entry(
        "energy_balance",
        "MWh",
        signed=True,
        time_varying=True,
        aggregation="sum",
        needs_results=True,
    ),
]

_BRANCH_STATISTICS: list[SourceEntry] = [
    _stat_entry(
        "nominal_capacity",
        UNITS["nominal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=False,
    ),
    _stat_entry(
        "optimal_capacity",
        UNITS["optimal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=True,
    ),
    _stat_entry(
        "expanded_capacity",
        UNITS["expanded_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
        needs_results=True,
    ),
    _stat_entry(
        "flow",
        "MW",
        signed=True,
        time_varying=True,
        aggregation="mean",
        needs_results=True,
    ),
]


def _static_entry(
    name: str,
    *,
    kind: Literal["numeric", "categorical"],
    unit: str | None,
    default: Any,
    min_value: float | None,
) -> SourceEntry:
    signed = kind == "numeric" and (_is_negative(default) or _is_negative(min_value))
    return SourceEntry(
        name=name,
        location="static",
        unit=unit,
        default=(
            clean_float(default)
            if kind == "numeric"
            else (None if default is None else str(default))
        ),
        dtype=kind,
        signed=signed,
        time_varying=False,
        aggregation=None,
        needs_results=False,
    )


def _input_entry(name: str, spec: SourceSpec, min_value: float | None) -> SourceEntry:
    signed = _is_negative(spec["default"]) or _is_negative(min_value)
    return SourceEntry(
        name=name,
        location="input",
        unit=spec["unit"],
        default=clean_float(spec["default"]),
        dtype="numeric",
        signed=signed,
        time_varying=True,
        aggregation=source_aggregation(spec["unit"]),
        needs_results=False,
    )


def _output_entry(
    name: str, attr: _RegistryAttr, min_value: float | None
) -> SourceEntry:
    signed = _is_negative(attr.default) or _is_negative(min_value)
    return SourceEntry(
        name=name,
        location="output",
        unit=attr.unit,
        default=clean_float(attr.default),
        dtype="numeric",
        signed=signed,
        time_varying=attr.varying,
        aggregation=source_aggregation(attr.unit) if attr.varying else None,
        needs_results=True,
    )


def _component_columns(sql: RecordSQL, component: str) -> list[SourceEntry]:
    """Every selectable column source for `component`, sorted by name.

    Unions three sets: the manifest's own static and time-varying input
    attributes (the topology `bus` column dropped; a non-numeric time-varying
    attribute would be dropped too, but `attribute_specs` reports every
    varying attribute as `DOUBLE`, so that branch is defensive and never
    currently trips), the static frame's frame-only columns (present in
    `static_columns` but not declared by the manifest), and the pypsa
    registry's numeric Output attributes the record actually holds.
    """
    specs = sql.attribute_specs(component)
    static_columns = sql.static_columns(component)

    static_specs: dict[str, SourceSpec] = {}
    input_specs: dict[str, SourceSpec] = {}
    for name, spec in specs.items():
        if name == _TOPOLOGY_ATTRIBUTE:
            continue
        kind = _duckdb_kind(spec["dtype"])
        if spec["time_varying"]:
            if kind == "numeric":
                input_specs[name] = spec
        else:
            static_specs[name] = spec

    frame_only = sorted(set(static_columns) - set(specs))

    # A manifest-declared static attribute the frame does not actually carry
    # as a column has nothing to `MIN(...)` - skip it and let `_static_entry`
    # fall back to its manifest default alone (`mins.get(name)` reads `None`).
    static_numeric = [
        name
        for name, spec in static_specs.items()
        if _duckdb_kind(spec["dtype"]) == "numeric" and name in static_columns
    ]
    static_numeric += [
        name for name in frame_only if _duckdb_kind(static_columns[name]) == "numeric"
    ]
    mins = _static_mins(sql, component, static_numeric)

    entries: dict[str, SourceEntry] = {}
    for name, spec in static_specs.items():
        kind = _duckdb_kind(spec["dtype"])
        entries[name] = _static_entry(
            name,
            kind=kind,
            unit=spec["unit"],
            default=spec["default"],
            min_value=mins.get(name),
        )
    for name in frame_only:
        kind = _duckdb_kind(static_columns[name])
        entries[name] = _static_entry(
            name, kind=kind, unit=None, default=None, min_value=mins.get(name)
        )

    static_view = sql.static(component)
    for name, spec in input_specs.items():
        min_value = _long_min(sql, sql.attribute(name), static_view)
        entries[name] = _input_entry(name, spec, min_value)

    for name, attr in _numeric_registry_outputs(component).items():
        if name not in sql.outputs or name in entries:
            continue
        min_value = _long_min(sql, sql.output(name), static_view)
        entries[name] = _output_entry(name, attr, min_value)

    return sorted(entries.values(), key=lambda entry: entry["name"])


def network_map_sources(record_path: Path) -> MapSources:
    """The map source catalog for the record at `record_path`.

    Statistics are fixed metadata, always present. Columns list one key per
    `MAP_COMPONENTS` type the record actually holds, each a sorted list of
    every static/input/output source that type carries.
    """
    with record_sql(record_path) as sql:
        has_results = bool(sql.outputs & RESULT_OUTPUTS)
        columns = {
            component: _component_columns(sql, component)
            for component in MAP_COMPONENTS
            if component in sql.components
        }
        return MapSources(
            has_results=has_results,
            statistics={"bus": _BUS_STATISTICS, "branch": _BRANCH_STATISTICS},
            columns=columns,
        )


# --- values service ----------------------------------------------------


class SourceValues(TypedDict):
    """One source's actual data, every member of `component`, sorted by name.

    `values` holds one inner list per step, aligned with `name` - exactly one
    inner list and `steps=None` for a non-varying source, whose single list
    is instead the per-member value itself.
    """

    component: str
    source: str
    unit: str | None
    dtype: Literal["numeric", "categorical"]
    time_varying: bool
    aggregation: Literal["sum", "mean"] | None
    datetime: bool
    step: Step
    horizon: MapHorizon | None
    steps: MapFrameSteps | None
    name: list[str]
    values: list[list[float | str | None]]


def network_source_values(
    record_path: Path,
    component: str,
    source: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValues:
    """One source's per-member (and, if time-varying, per-step) data.

    `component` must be in `MAP_COMPONENTS` and held by the record
    (`ComponentNotFoundError` otherwise, checked before `source` ever reaches
    `resolve_source`), and `source` resolves through `resolve_source`
    (`UnknownSourceError` otherwise). The member set is every member of the
    static frame, sorted by name, with no active filter.

    Window and step behave exactly like `network_map_frames`: `step` defaults
    to `pick_step` of the whole horizon, is coerced to `"snapshot"` off a
    non-timestamp axis, and `start`/`end` window the snapshots
    inclusive/exclusive.
    """
    with record_sql(record_path) as sql:
        if component not in MAP_COMPONENTS or component not in sql.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)

        resolved = resolve_source(sql, component, source)
        members = _members(sql, component)
        member_rows = _member_rows(sql, component, resolved, members)

        is_datetime = sql.snapshot_is_timestamp
        axis = map_time.axis(sql)
        horizon, span_hours = map_time.horizon(axis, is_datetime=is_datetime)
        effective_step = map_time.effective_step(
            step, is_datetime=is_datetime, span_hours=span_hours
        )

        if not resolved.time_varying:
            values = _static_values(
                sql, component, source, resolved, members, member_rows
            )
            return SourceValues(
                component=component,
                source=source,
                unit=resolved.unit,
                dtype=resolved.dtype,
                time_varying=False,
                aggregation=None,
                datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
                steps=None,
                name=members,
                values=[values],
            )

        window = Window(
            is_datetime=is_datetime, step=effective_step, start=start, end=end
        )
        steps_meta, step_values = _time_varying_values(
            sql, source, resolved, members, member_rows, window
        )
        return SourceValues(
            component=component,
            source=source,
            unit=resolved.unit,
            dtype=resolved.dtype,
            time_varying=True,
            aggregation=source_aggregation(resolved.unit),
            datetime=is_datetime,
            step=effective_step,
            horizon=horizon,
            steps=steps_meta,
            name=members,
            values=step_values,
        )


def _members(sql: RecordSQL, component: str) -> list[str]:
    """Every member of `component`'s static frame, sorted - no active filter.

    The geo payload draws inactive members too, so the values service must
    hand back one value per member regardless of `active`.
    """
    view = sql.static(component)
    frame = sql.query(f"SELECT name FROM {view} ORDER BY name")  # noqa: S608
    return list(frame["name"])


def _canonical_port_bus(sql: RecordSQL, component: str) -> dict[str, str]:
    """`name -> bus` of each member's canonical port, for a connection-scoped read.

    The attached bus for a one-port type, the first output port (lowest
    connection `order_key` among `role="output"` rows) for a branch type -
    mirroring pypsa's own port-1 reading of `Link.efficiency`.
    """
    conn_view = sql.connections_of(component)
    conns = sql.query(f"SELECT name, bus, role, order_key FROM {conn_view}")  # noqa: S608
    attached = conns[conns["role"] == "attached"]
    if not attached.empty:
        return dict(zip(attached["name"], attached["bus"], strict=True))
    outputs = conns[conns["role"] == "output"].sort_values("order_key")
    first = outputs.drop_duplicates(subset="name", keep="first")
    return dict(zip(first["name"], first["bus"], strict=True))


def _member_rows(
    sql: RecordSQL, component: str, resolved: ResolvedSource, members: list[str]
) -> list[dict[str, object]]:
    """The member row set backing every long-view CTE, scanned once per request.

    Keyed by each member's canonical port bus when `resolved.connection` is
    set (one `connections_of` scan), by `members` alone otherwise - `members`
    is `network_source_values`'s own already-fetched static-frame read, never
    a second scan of it.
    """
    if resolved.connection:
        canonical = _canonical_port_bus(sql, component)
        return [{"name": name, "bus": bus} for name, bus in canonical.items()]
    return [{"name": name} for name in members]


def _member_rows_cte(
    rows: list[dict[str, object]], *, connection: bool
) -> tuple[str, dict[str, object]]:
    """A `members` CTE and its bind params, from an already-computed row set.

    Passed as a bound `LIST<STRUCT>` and unnested, rather than pulling the
    whole long view into pandas first.
    """
    select = "r.name AS name, r.bus AS bus" if connection else "r.name AS name"
    cte = f"WITH members AS (SELECT {select} FROM (SELECT UNNEST($rows) AS r))"  # noqa: S608
    return cte, {"rows": rows}


def _broadcast_values(
    sql: RecordSQL, view: str, rows: list[dict[str, object]], resolved: ResolvedSource
) -> pd.Series:
    """`name -> value` of every `snapshot IS NULL` ("broadcast") row of `view`.

    A broadcast row is a scalar override applying to every snapshot rather
    than a genuine per-snapshot series. Restricted to `rows`' own members
    (and their canonical port bus, when connection-scoped), and duplicate
    rows for one member are summed, mirroring `map_metrics._opt_column`.
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    query = (
        f"{cte} SELECT o.name AS name, SUM(o.value) AS value "  # noqa: S608
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        "WHERE o.snapshot IS NULL GROUP BY o.name"
    )
    frame = sql.query(query, params)
    return pd.Series(frame["value"].to_numpy(), index=frame["name"])


def _covered_grouped(
    sql: RecordSQL,
    view: str,
    rows: list[dict[str, object]],
    resolved: ResolvedSource,
    window: Window,
) -> pd.DataFrame:
    """`(step_start, name, sum_value, cnt)` of `view`'s per-snapshot, non-null rows.

    Window-filtered and bucketed exactly like `map_frames`' own grouped-sum
    queries: grouped to `(name, step_start)` in DuckDB rather than pulled
    whole into pandas, restricted to `rows`' own members (and their canonical
    port bus, when connection-scoped). A NULL `value` (pypsa's own encoding
    for an unassigned dual, e.g. a whole-column-NaN `mu_upper`) is excluded
    from the covered set entirely, so such a row falls through the coalesce
    to the member's broadcast/default like a genuinely absent one - counting
    it would both skip it from `SUM` (NULL) and count it in `COUNT(*)`,
    zeroing out the fallback term for a step that is actually uncovered.
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    step_expr = map_time.step_expr("o.snapshot", window)
    where, window_params = map_time.window_conditions("o.snapshot", window)
    params.update(window_params)
    null_guard = "o.snapshot IS NOT NULL AND o.value IS NOT NULL"
    condition = f"{where} AND {null_guard}" if where else f"WHERE {null_guard}"
    query = (
        f"{cte} SELECT {step_expr} AS step_start, o.name AS name, "  # noqa: S608
        "SUM(o.value) AS sum_value, COUNT(*) AS cnt "
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        f"{condition} GROUP BY step_start, o.name"
    )
    return sql.query(query, params)


def _static_values(
    sql: RecordSQL,
    component: str,
    source: str,
    resolved: ResolvedSource,
    members: list[str],
    member_rows: list[dict[str, object]],
) -> list[float | str | None]:
    """Every member's value of a non-varying `source`, aligned with `members`.

    A static column reads straight from the wide frame. A manifest attribute
    the frame never materialised (every member holds its default) reads the
    manifest default for every member. A non-varying output reads its
    `snapshot IS NULL` broadcast row, falling back to the registry default.
    """
    if resolved.location == "static":
        static_columns = sql.static_columns(component)
        if source in static_columns:
            view = sql.static(component)
            quoted = _quote_identifier(source)
            frame = sql.query(
                f"SELECT name, {quoted} AS value FROM {view} ORDER BY name"  # noqa: S608
            )
            by_name = dict(zip(frame["name"], frame["value"], strict=True))
        else:
            by_name = {}
    else:
        view = sql.output(source)
        by_name = _broadcast_values(sql, view, member_rows, resolved).to_dict()

    raw = [by_name.get(member, resolved.default) for member in members]
    if resolved.dtype == "numeric":
        return [clean_float(v) for v in raw]
    return [None if pd.isna(v) else str(v) for v in raw]


def _time_varying_values(
    sql: RecordSQL,
    source: str,
    resolved: ResolvedSource,
    members: list[str],
    member_rows: list[dict[str, object]],
    window: Window,
) -> tuple[MapFrameSteps, list[list[float | str | None]]]:
    """Per-member, per-step values of a time-varying `source`.

    `coalesce(per-snapshot row, broadcast row, default)` over each step's
    snapshots, without ever materialising the member x snapshot grid:
    per-snapshot rows are grouped to `(name, step_start) -> (sum, count)` in
    DuckDB, each member's fallback (its broadcast value, else the source's
    own default) covers the rest of the step's weight -
    `covered_sum + (step_weight - covered_count) * fallback`, divided by
    `step_weight` too when the source means rather than sums.
    """
    view = (
        sql.output(source) if resolved.location == "output" else sql.attribute(source)
    )
    bucketed = bucketed_axis(sql, window)
    steps_meta, step_start_to_label = steps_metadata(
        bucketed, is_datetime=window.is_datetime
    )
    steps = steps_meta["start"]
    if not steps:
        return steps_meta, []
    if not members:
        return steps_meta, [[] for _ in steps]

    broadcast = _broadcast_values(sql, view, member_rows, resolved)
    fallback = broadcast.reindex(members)
    fallback = fallback.where(fallback.notna(), resolved.default)

    grouped = _covered_grouped(sql, view, member_rows, resolved, window)
    if grouped.empty:
        sums = pd.DataFrame(0.0, index=members, columns=steps)
        counts = pd.DataFrame(0.0, index=members, columns=steps)
    else:
        labelled = grouped.assign(
            step_label=grouped["step_start"].map(step_start_to_label)
        ).dropna(subset=["step_label"])
        if labelled.empty:
            sums = pd.DataFrame(0.0, index=members, columns=steps)
            counts = pd.DataFrame(0.0, index=members, columns=steps)
        else:
            sums = (
                labelled.pivot_table(
                    index="name",
                    columns="step_label",
                    values="sum_value",
                    aggfunc="sum",
                )
                .reindex(index=members, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )
            counts = (
                labelled.pivot_table(
                    index="name", columns="step_label", values="cnt", aggfunc="sum"
                )
                .reindex(index=members, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )

    weight = pd.Series(steps_meta["weight"], index=steps)
    uncovered = counts.rsub(weight)
    # A fully-covered cell must contribute exactly 0 regardless of `fallback`
    # (`0 * nan` is `nan`, not 0) - the fallback is irrelevant once every
    # snapshot in the step already has its own row.
    extra = uncovered.mul(fallback, axis=0).where(uncovered != 0, 0.0)
    total = sums.add(extra)
    if source_aggregation(resolved.unit) == "mean":
        total = total.div(weight)

    values: list[list[float | str | None]] = [
        [clean_float(v) for v in row] for row in total.to_numpy().T
    ]
    return steps_meta, values
