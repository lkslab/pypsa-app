"""The map lens' source catalog: which columns a component type can be sized/colored by.

Pure metadata, built from the record's manifest (`RecordSQL.attribute_specs`,
`RecordSQL.static_columns`) and pypsa's own component-attrs registry, reached
through `record_sources.py`'s component-agnostic resolution and value
machinery. A "source" is one column a map layer can bind to: a fixed
capacity/flow statistic (still served by `map_metrics`/`map_frames`), a
static or manifest-declared input attribute, or a numeric output attribute
the record actually holds.

This module owns the map lens' own restriction to `MAP_COMPONENTS` - the
node type and its three branch types, the only ones the map renders - gating
on it before ever delegating to `record_sources`, which carries no such
restriction itself.

`resolve_source` and `source_aggregation` back `network_source_values`, which
fetches one source's actual per-member (and, for a time-varying source,
per-step) data for a component type - the map lens' size/color layer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypedDict

import pandas as pd

from pypsa_app.backend.services import map_time
from pypsa_app.backend.services.map_metrics import RESULT_OUTPUTS, UNITS
from pypsa_app.backend.services.map_time import MapFrameSteps, MapHorizon, Step, Window
from pypsa_app.backend.services.record import ComponentNotFoundError, record_sql
from pypsa_app.backend.services.record_sources import (
    _duckdb_kind,
    _numeric_registry_outputs,
    _quote_identifier,
    _RegistryAttr,
    resolve_source,
    source_aggregation,
    static_values,
    time_varying_values,
)
from pypsa_app.backend.services.record_sources import member_rows as record_member_rows
from pypsa_app.backend.services.record_sources import members as record_members
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL, SourceSpec

# The map's node type and its three branch types, the only ones the map lens
# renders.
MAP_COMPONENTS = ("Bus", "Line", "Link", "Transformer")

# The manifest's own name for a component's port-topology column (`bus0`/
# `bus1`/... folded into one `bus` column by the record's connection schema).
# It identifies where a member connects, never a source of data to size or
# color by.
_TOPOLOGY_ATTRIBUTE = "bus"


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


def _is_negative(value: Any) -> bool:
    """Whether `value` reads as a negative number, `False` for anything else."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return not pd.isna(number) and number < 0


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
        member_names = record_members(sql, component)
        rows = record_member_rows(sql, component, resolved, member_names)

        is_datetime = sql.snapshot_is_timestamp
        axis = map_time.axis(sql)
        horizon, span_hours = map_time.horizon(axis, is_datetime=is_datetime)
        effective_step = map_time.effective_step(
            step, is_datetime=is_datetime, span_hours=span_hours
        )

        if not resolved.time_varying:
            values = static_values(sql, component, source, resolved, member_names, rows)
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
                name=member_names,
                values=[values],
            )

        window = Window(
            is_datetime=is_datetime, step=effective_step, start=start, end=end
        )
        steps_meta, step_values = time_varying_values(
            sql, source, resolved, member_names, rows, window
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
            name=member_names,
            values=step_values,
        )
