"""Statistics over stored network records, free of the app and any web stack.

The read side of a stored record. `open_record` hands out a cached
`RecordReader`: one DuckDB cursor over the record's views, with typed reads for
attributes, the snapshot axis and static tables. `compute_statistics` runs a
`StatisticsQuery` over the same reader. Nothing here writes a record or touches
a database other than the record's own. SQL text lives only inside this
package.

Import from `recordstats`, not from its submodules. Names load on first use,
so a caller that only needs the parameter models does not pull in pandas,
DuckDB or pypsa.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from recordstats.attributes import AttributeValues, ResolvedAttribute
    from recordstats.axis import Horizon, StepAxis
    from recordstats.cache import (
        clear_record_cache,
        open_record,
        record_cache_misses,
        set_cache_capacity,
    )
    from recordstats.composition import (
        BusCarrierSummary,
        SnapshotSummary,
        atmosphere_carrier,
        is_mass_unit,
    )
    from recordstats.engine import METRICS, MetricSpec, compute_statistics
    from recordstats.errors import (
        AttributeNotFoundError,
        ComponentNotFoundError,
        CorruptRecordError,
        FlatRecordRequired,
        RecordReadError,
        RecordStatsError,
        StaleRecordError,
        StatisticsQueryError,
    )
    from recordstats.groupers import known_groupers
    from recordstats.query import (
        CAPACITY_METRICS,
        COMPONENTS,
        STATIC_METRICS,
        StatisticsFrame,
        StatisticsQuery,
        parse_query,
    )
    from recordstats.reader import RecordReader, sliced
    from recordstats.record import load_network
    from recordstats.time import Window
    from recordstats.views import (
        PeriodWeighting,
        RecordMeta,
        ScenarioWeight,
        SourceSpec,
    )
    from recordstats.vocabulary import (
        CostType,
        Metric,
        SnapshotWindow,
        StatisticsFilters,
        StatisticsParams,
        Step,
    )

_EXPORTS: dict[str, str] = {
    "is_mass_unit": "recordstats.composition",
    "atmosphere_carrier": "recordstats.composition",
    "SnapshotSummary": "recordstats.composition",
    "BusCarrierSummary": "recordstats.composition",
    "AttributeNotFoundError": "recordstats.errors",
    "AttributeValues": "recordstats.attributes",
    "CAPACITY_METRICS": "recordstats.query",
    "COMPONENTS": "recordstats.query",
    "ComponentNotFoundError": "recordstats.errors",
    "CorruptRecordError": "recordstats.errors",
    "CostType": "recordstats.vocabulary",
    "FlatRecordRequired": "recordstats.errors",
    "Horizon": "recordstats.axis",
    "METRICS": "recordstats.engine",
    "Metric": "recordstats.vocabulary",
    "MetricSpec": "recordstats.engine",
    "PeriodWeighting": "recordstats.views",
    "RecordMeta": "recordstats.views",
    "RecordReadError": "recordstats.errors",
    "RecordReader": "recordstats.reader",
    "RecordStatsError": "recordstats.errors",
    "ResolvedAttribute": "recordstats.attributes",
    "STATIC_METRICS": "recordstats.query",
    "ScenarioWeight": "recordstats.views",
    "SnapshotWindow": "recordstats.vocabulary",
    "SourceSpec": "recordstats.views",
    "StaleRecordError": "recordstats.errors",
    "StatisticsFilters": "recordstats.vocabulary",
    "StatisticsFrame": "recordstats.query",
    "StatisticsParams": "recordstats.vocabulary",
    "StatisticsQuery": "recordstats.query",
    "StatisticsQueryError": "recordstats.errors",
    "Step": "recordstats.vocabulary",
    "StepAxis": "recordstats.axis",
    "Window": "recordstats.time",
    "clear_record_cache": "recordstats.cache",
    "compute_statistics": "recordstats.engine",
    "known_groupers": "recordstats.groupers",
    "load_network": "recordstats.record",
    "open_record": "recordstats.cache",
    "parse_query": "recordstats.query",
    "record_cache_misses": "recordstats.cache",
    "set_cache_capacity": "recordstats.cache",
    "sliced": "recordstats.reader",
}

__all__ = [
    "CAPACITY_METRICS",
    "COMPONENTS",
    "METRICS",
    "STATIC_METRICS",
    "AttributeNotFoundError",
    "AttributeValues",
    "BusCarrierSummary",
    "ComponentNotFoundError",
    "CorruptRecordError",
    "CostType",
    "FlatRecordRequired",
    "Horizon",
    "Metric",
    "MetricSpec",
    "PeriodWeighting",
    "RecordMeta",
    "RecordReadError",
    "RecordReader",
    "RecordStatsError",
    "ResolvedAttribute",
    "ScenarioWeight",
    "SnapshotSummary",
    "SnapshotWindow",
    "SourceSpec",
    "StaleRecordError",
    "StatisticsFilters",
    "StatisticsFrame",
    "StatisticsParams",
    "StatisticsQuery",
    "StatisticsQueryError",
    "Step",
    "StepAxis",
    "Window",
    "atmosphere_carrier",
    "clear_record_cache",
    "compute_statistics",
    "is_mass_unit",
    "known_groupers",
    "load_network",
    "open_record",
    "parse_query",
    "record_cache_misses",
    "set_cache_capacity",
    "sliced",
]


# Hidden from the checker, since mypy would type any unknown name as `Any` through a
# module `__getattr__`.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        module = _EXPORTS.get(name)
        if module is None:
            msg = f"module 'recordstats' has no attribute {name!r}"
            raise AttributeError(msg)
        value = getattr(import_module(module), name)
        globals()[name] = value
        return value


def __dir__() -> list[str]:
    return sorted(__all__)
