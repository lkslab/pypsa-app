"""The map lens' source catalog: which columns a component type can be sized/colored by.

Pure metadata, built from the record's manifest (`RecordSQL.attribute_specs`,
`RecordSQL.static_columns`) and pypsa's own component-attrs registry
(`pypsa.components.types.get`, read for its static metadata only - never a
`pypsa.Network` built from the record). A "source" is one column a map layer
can bind to: a fixed capacity/flow statistic (still served by `map_metrics`/
`map_frames`), a static or manifest-declared input attribute, or a numeric
output attribute the record actually holds.

`resolve_source` and `source_aggregation` are module-internal, consumed by the
values service (a later task) to fetch one source's actual data for a
component type.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import pandas as pd
import pypsa

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.map_metrics import RESULT_OUTPUTS, UNITS
from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL, SourceSpec

# The map's node type and its three branch types, the only ones the map lens
# renders. Order matches `columns`' population order; the dict itself is
# insertion-ordered but callers should not rely on that over `sorted` names.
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

# Aggregating a time-varying source by sum rather than mean: extensive
# quantities (power/energy), everything else (prices, ratios, angles) is
# intensive and means.
_SUM_UNITS = frozenset({"MW", "MVar", "MVA", "MWh"})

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

    Extensive units (power and energy) sum; everything else (prices, ratios,
    angles) means.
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
        default=clean_float(default) if kind == "numeric" else default,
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
    attributes (the topology `bus` column and any non-numeric time-varying
    attribute dropped), the static frame's frame-only columns (present in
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
