"""The map lens' source catalog, the attributes a component type can be drawn by.

Pure metadata read through `RecordReader`, restricted to `MAP_COMPONENTS` (the node
type and its three branch types), which the record's reads carry no restriction for.
A source is one attribute a map layer can bind to: a fixed capacity/flow statistic
(served by `map.metrics`/`map.frames`), a static or manifest-declared input
attribute, or a numeric output attribute the record holds.

`network_source_values` fetches one source's per-member (and per-step) data for a
component type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypedDict

import pandas as pd

from pypsa_app.backend.schemas.network import (
    MapFrameSteps,
    MapHorizon,
    MapSourcesResponse,
    SourceValuesResponse,
)
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import ComponentNotFoundError, Step, open_record

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader

# The map's node type and its three branch types, the only ones the map lens
# renders.
MAP_COMPONENTS = ("Bus", "Line", "Link", "Transformer")

UNITS: dict[str, str] = {
    "installed_capacity": "MW",
    "optimal_capacity": "MW",
    "expanded_capacity": "MW",
    "capex": "currency",
    "nominal_capacity": "MW",
}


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


def _is_negative(value: Any) -> bool:
    """Whether `value` reads as a negative number, `False` for anything else."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return not pd.isna(number) and number < 0


def _stat_entry(
    name: str,
    unit: str,
    *,
    signed: bool,
    time_varying: bool,
    aggregation: Literal["sum", "mean"] | None,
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
    )


# Fixed, record-independent. Order is the catalog's own display order.
# Statistics in `_RESULT_STATISTICS` only list on a solved record.
_RESULT_STATISTICS = frozenset(
    {"optimal_capacity", "expanded_capacity", "capex", "energy_balance", "flow"}
)

_BUS_STATISTICS: list[SourceEntry] = [
    _stat_entry(
        "installed_capacity",
        UNITS["installed_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "optimal_capacity",
        UNITS["optimal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "expanded_capacity",
        UNITS["expanded_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "capex",
        UNITS["capex"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "energy_balance",
        "MWh",
        signed=True,
        time_varying=True,
        aggregation="sum",
    ),
]

_BRANCH_STATISTICS: list[SourceEntry] = [
    _stat_entry(
        "nominal_capacity",
        UNITS["nominal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "optimal_capacity",
        UNITS["optimal_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "expanded_capacity",
        UNITS["expanded_capacity"],
        signed=False,
        time_varying=False,
        aggregation=None,
    ),
    _stat_entry(
        "flow",
        "MW",
        signed=True,
        time_varying=True,
        aggregation="mean",
    ),
]


def _attribute_entry(reader: RecordReader, component: str, name: str) -> SourceEntry:
    resolved = reader.resolve_attribute(component, name)
    numeric = resolved.dtype == "numeric"
    low = reader.attribute_range(component, name)[0]
    signed = numeric and (_is_negative(resolved.default) or _is_negative(low))
    default = resolved.default
    return SourceEntry(
        name=name,
        location=resolved.location,
        unit=resolved.unit,
        default=(
            clean_float(default)
            if numeric
            else (None if default is None else str(default))
        ),
        dtype=resolved.dtype,
        signed=signed,
        time_varying=resolved.time_varying,
        aggregation=resolved.aggregation if resolved.time_varying else None,
    )


def _component_attributes(reader: RecordReader, component: str) -> list[SourceEntry]:
    """Every selectable attribute source for `component`, sorted by name."""
    names = {
        *reader.attribute_specs(component),
        *reader.static_columns(component),
        *reader.output_specs(component),
    }
    return [_attribute_entry(reader, component, name) for name in sorted(names)]


def network_map_sources(record_path: Path) -> MapSourcesResponse:
    """The map source catalog for the record at `record_path`.

    Statistics are fixed metadata, the result ones dropped on an unsolved
    record. Attributes list one key per `MAP_COMPONENTS` type the record
    actually holds, each a sorted list of every static/input/output source
    that type carries.
    """
    with open_record(record_path) as reader:
        solved = reader.has_results
        attributes = {
            component: _component_attributes(reader, component)
            for component in MAP_COMPONENTS
            if component in reader.components
        }
        return MapSourcesResponse(
            statistics={
                "bus": _statistics(_BUS_STATISTICS, solved=solved),
                "branch": _statistics(_BRANCH_STATISTICS, solved=solved),
            },
            attributes=attributes,
        )


def _statistics(entries: list[SourceEntry], *, solved: bool) -> list[SourceEntry]:
    if solved:
        return entries
    return [entry for entry in entries if entry["name"] not in _RESULT_STATISTICS]


# --- values service ----------------------------------------------------


def network_source_values(
    record_path: Path,
    component: str,
    source: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    """One source's per-member (and, if time-varying, per-step) data.

    Raises `ComponentNotFoundError` for a component outside `MAP_COMPONENTS` or the
    record, `AttributeNotFoundError` for an unknown `source`. Members are every member
    of the static frame, sorted by name. Window and step behave as in
    `network_map_frames`.
    """
    with open_record(record_path) as reader:
        reader.require_flat()
        if component not in MAP_COMPONENTS or component not in reader.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)

        read = reader.attribute_values(
            component, source, step=step, start=start, end=end
        )
        resolved = read.resolved
        horizon = reader.horizon()
        return SourceValuesResponse(
            component=component,
            source=source,
            unit=resolved.unit,
            dtype=resolved.dtype,
            time_varying=resolved.time_varying,
            aggregation=resolved.aggregation if resolved.time_varying else None,
            datetime=reader.snapshot_is_timestamp,
            step=reader.effective_step(step),
            horizon=None if horizon is None else MapHorizon(**horizon),
            steps=(
                None
                if read.steps is None
                else MapFrameSteps(start=read.steps.start, weight=read.steps.weight)
            ),
            name=read.members,
            values=read.values,
        )
