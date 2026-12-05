"""The map's source catalog, the attributes a component type can be drawn by.

Pure metadata read through `RecordReader`, restricted to `MAP_COMPONENTS` (the node
type and its three branch types), which the record's reads carry no restriction for.
A source is one attribute a map layer can bind to: a statistic derived from
`recordstats.METRICS`, a static or manifest-declared input
attribute, or a numeric output attribute the record holds.

`services.map.values` serves one listed source's numbers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

from pypsa_app.backend.schemas.network import (
    MapSourcesResponse,
    MapTarget,
    SourceEntry,
)
from pypsa_app.backend.services.map.carriers import resolve_carrier
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import (
    METRICS,
    STATIC_METRICS,
    SnapshotWindow,
    StatisticsFilters,
    StatisticsQuery,
    Step,
    open_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader, ResolvedAttribute

# The node type and three branch types the map renders.
MAP_COMPONENTS = ("Bus", "Line", "Link", "Transformer")

BRANCH_COMPONENTS = ("Line", "Link", "Transformer")

# The engine's branch set; `Process` keeps branch-scoped metrics branch-only.
_ENGINE_BRANCH_TYPES = frozenset({*BRANCH_COMPONENTS, "Process"})

_NETWORK = "record"


def statistic_ref(metric: str) -> str:
    """The `map/values` source string of statistic `metric`."""
    return f"s:{metric}"


def attribute_ref(component: str, name: str) -> str:
    """The `map/values` source string of attribute `name` of `component`."""
    return f"a:{component}.{name}"


def _is_negative(value: Any) -> bool:
    """Whether `value` reads as a negative number, `False` for anything else."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return not pd.isna(number) and number < 0


EXCLUDED_METRICS: frozenset[str] = frozenset(
    {
        # A whole-system total, with no per-bus or per-branch meaning.
        "system_cost",
        "fom",
        # The engine raises on records with annuitised capital costs, which only
        # computing would detect.
        "overnight_cost",
    }
)


def metric_targets(metric: str) -> frozenset[MapTarget]:
    """The map targets `metric` reaches, from the component types it scopes."""
    scope = METRICS[metric].components(
        StatisticsQuery(metric=metric, networks=[_NETWORK])
    )
    targets: set[MapTarget] = set()
    if any(c not in _ENGINE_BRANCH_TYPES for c in scope):
        targets.add("bus")
    if any(c in _ENGINE_BRANCH_TYPES for c in scope):
        targets.add("branch")
    return frozenset(targets)


def statistic_query(
    metric: str,
    target: MapTarget,
    resolved: str,
    *,
    step: Step | Literal["all"] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    is_datetime: bool,
) -> StatisticsQuery:
    """The engine query of `metric` on `target` for bus carrier `resolved`."""
    filters = StatisticsFilters(
        bus_carrier=resolved,
        **(
            {"components": list(BRANCH_COMPONENTS), "at_port": 0}
            if target == "branch"
            else {}
        ),
    )
    static = metric in STATIC_METRICS
    window = None
    if not static and (start is not None or end is not None) and is_datetime:
        window = SnapshotWindow(start=start, end=end)
    return StatisticsQuery(
        metric=metric,
        networks=[_NETWORK],
        filters=filters,
        groupby=["bus", "carrier"] if target == "bus" else ["name"],
        drop_zero=False,
        step=None if static or step in (None, "all") else step,
        window=window,
    )


def statistic_listed(reader: RecordReader, metric: str, target: MapTarget) -> bool:
    """Whether the catalog lists `metric` on `target` for this record."""
    if metric in EXCLUDED_METRICS or target not in metric_targets(metric):
        return False
    return reader.has_results or not METRICS[metric].requires_results


def statistic_entries(
    reader: RecordReader, target: MapTarget, resolved: str
) -> list[SourceEntry]:
    """The statistic sources of `target`, one per listed metric, in `METRICS` order."""
    entries = []
    for metric, spec in METRICS.items():
        if not statistic_listed(reader, metric, target):
            continue
        static = metric in STATIC_METRICS
        query = statistic_query(
            metric, target, resolved, is_datetime=reader.snapshot_is_timestamp
        )
        entries.append(
            SourceEntry(
                name=metric,
                label=spec.name,
                ref=statistic_ref(metric),
                kind="statistic",
                location="statistic",
                unit=reader.statistics_unit(query),
                default=None,
                dtype="numeric",
                signed=spec.signed,
                time_varying=not static,
                aggregation=(None if static else ("sum" if spec.additive else "mean")),
            )
        )
    return entries


def attribute_signed(
    reader: RecordReader, component: str, name: str, resolved: ResolvedAttribute
) -> bool:
    """Whether a numeric attribute can read negative: its default or range minimum."""
    if resolved.dtype != "numeric":
        return False
    low = reader.attribute_range(component, name)[0]
    return _is_negative(resolved.default) or _is_negative(low)


def _attribute_entry(reader: RecordReader, component: str, name: str) -> SourceEntry:
    resolved = reader.resolve_attribute(component, name)
    numeric = resolved.dtype == "numeric"
    signed = attribute_signed(reader, component, name, resolved)
    default = resolved.default
    return SourceEntry(
        name=name,
        description=resolved.description,
        ref=attribute_ref(component, name),
        kind="attribute",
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


def network_map_sources(
    record_path: Path, bus_carrier: str | None
) -> MapSourcesResponse:
    """The map source catalog for the record at `record_path`.

    Statistics are the `METRICS` each target reaches for the resolved bus
    carrier, empty for a record with no bus carrier. Attributes list one key per
    `MAP_COMPONENTS` type the record actually holds, each a sorted list of every
    static/input/output source that type carries.
    """
    with open_record(record_path) as reader:
        reader.require_flat()
        resolved = resolve_carrier(reader, bus_carrier)
        statistics: dict[str, list[SourceEntry]] = {"bus": [], "branch": []}
        if resolved is not None:
            statistics = {
                "bus": statistic_entries(reader, "bus", resolved),
                "branch": statistic_entries(reader, "branch", resolved),
            }
        attributes = {
            component: _component_attributes(reader, component)
            for component in MAP_COMPONENTS
            if component in reader.components
        }
        return MapSourcesResponse(statistics=statistics, attributes=attributes)
