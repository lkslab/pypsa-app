"""The statistics engine: one query in, one tidy frame out.

`compute_statistics` runs a `StatisticsQuery` against records, each under its
own `RecordSQL`, and concatenates the per-network frames with a `network`
column. A metric is one entry of `METRICS`, a `MetricSpec` naming its pypsa
default grouping, the components it counts, its compute function and its unit.
The metrics that are not registered yet fail with `NotImplementedError`
naming them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pandas as pd

from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.services.statistics import capacity, costs, market, operation
from pypsa_app.backend.services.statistics.assets import Computation, prepare
from pypsa_app.backend.services.statistics.query import (
    COMPONENTS,
    StatisticsFrame,
    StatisticsQuery,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL

__all__ = ["METRICS", "MetricSpec", "compute_on_record", "compute_statistics"]


@dataclass(frozen=True)
class MetricSpec:
    """How the engine computes one metric.

    `compute` returns the tidy frame for one record, without `network`:
    `dimension_columns` then `value`, unfiltered. `unit` names the frame's
    unit for one record, `None` when it is not one thing.
    """

    default_groupby: tuple[str, ...] | None
    compute: Callable[[Computation], pd.DataFrame]
    unit: Callable[[Computation], str | None]
    components: Callable[[StatisticsQuery], tuple[str, ...]] = lambda query: tuple(
        query.filters.components if query.filters.components is not None else COMPONENTS
    )
    # What `at_port` means when the query leaves it out. `None` keeps the
    # shared resolution (port 0, or every port once a bus carrier is set).
    at_port: int | Literal["all"] | None = None
    # The metric refuses an unknown grouper column itself, once it has rows.
    defer_groupby_check: bool = False


_CAPACITY = {
    "installed_capacity": capacity.installed_capacity,
    "optimal_capacity": capacity.optimal_capacity,
    "expanded_capacity": capacity.expanded_capacity,
}

_STATIC_COSTS = {
    "capex": costs.capex,
    "installed_capex": costs.installed_capex,
    "expanded_capex": costs.expanded_capex,
    "overnight_cost": costs.overnight_cost,
    "fom": costs.fom,
    "system_cost": costs.system_cost,
}

# Later metrics register here, one entry each.
METRICS: dict[str, MetricSpec] = {
    **{
        name: MetricSpec(
            default_groupby=("carrier",),
            compute=fn,
            unit=capacity.capacity_unit,
            components=capacity.capacity_components,
        )
        for name, fn in _CAPACITY.items()
    },
    **{
        name: MetricSpec(
            default_groupby=("carrier",),
            compute=fn,
            unit=costs.cost_unit,
            components=costs.static_cost_components,
        )
        for name, fn in _STATIC_COSTS.items()
    },
    "opex": MetricSpec(
        default_groupby=("carrier",),
        compute=costs.opex,
        unit=costs.cost_unit,
        components=costs.opex_components,
    ),
    "energy_balance": MetricSpec(
        default_groupby=("carrier", "bus_carrier"),
        compute=operation.energy_balance,
        unit=operation.energy_unit,
        components=operation.balance_components,
        at_port="all",
    ),
    "supply": MetricSpec(
        default_groupby=("carrier",),
        compute=operation.supply,
        unit=lambda _ctx: None,
        components=operation.balance_components,
        at_port="all",
    ),
    "withdrawal": MetricSpec(
        default_groupby=("carrier",),
        compute=operation.withdrawal,
        unit=lambda _ctx: None,
        components=operation.balance_components,
        at_port="all",
    ),
    "transmission": MetricSpec(
        default_groupby=("carrier",),
        compute=operation.transmission,
        unit=lambda _ctx: None,
        components=operation.transmission_components,
        at_port=0,
        defer_groupby_check=True,
    ),
    "curtailment": MetricSpec(
        default_groupby=("carrier",),
        compute=operation.curtailment,
        unit=lambda _ctx: "MWh",
    ),
    "capacity_factor": MetricSpec(
        default_groupby=("carrier",),
        compute=operation.capacity_factor,
        unit=lambda _ctx: "p.u.",
        components=capacity.capacity_components,
    ),
    "revenue": MetricSpec(
        default_groupby=("carrier",),
        compute=market.revenue,
        unit=costs.cost_unit,
        components=operation.balance_components,
        at_port="all",
    ),
    "market_value": MetricSpec(
        default_groupby=("carrier",),
        compute=market.market_value,
        unit=market.market_value_unit,
        components=operation.balance_components,
        at_port="all",
    ),
    "prices": MetricSpec(
        default_groupby=None,
        compute=market.prices,
        unit=market.prices_unit,
        components=lambda _query: (),
    ),
}


def _with_at_port(query: StatisticsQuery, spec: MetricSpec) -> StatisticsQuery:
    """`query` with the metric's own `at_port` default filled in."""
    if spec.at_port is None or query.filters.at_port is not None:
        return query
    filters = query.filters.model_copy(update={"at_port": spec.at_port})
    return query.model_copy(update={"filters": filters})


def _compute_record(
    query: StatisticsQuery, spec: MetricSpec, sql: RecordSQL
) -> tuple[pd.DataFrame, str | None]:
    """`query` over one open record: the unfiltered frame and its unit."""
    ctx = prepare(
        sql,
        _with_at_port(query, spec),
        spec.components(query),
        spec.default_groupby,
        check_groupby=not spec.defer_groupby_check,
    )
    return spec.compute(ctx), spec.unit(ctx)


def _spec_of(query: StatisticsQuery) -> MetricSpec:
    spec = METRICS.get(query.metric)
    if spec is None:
        msg = f"the {query.metric} statistic is not implemented yet"
        raise NotImplementedError(msg)
    return spec


def _finish(
    query: StatisticsQuery, frames: list[pd.DataFrame], units: set[str | None]
) -> StatisticsFrame:
    multi = len(query.networks) > 1
    frame = pd.concat(frames, ignore_index=True)
    columns = [c for c in frame.columns if c not in {"network", "value"}]
    frame = frame[(["network"] if multi else []) + columns + ["value"]]
    if query.drop_zero:
        frame = frame[frame["value"].notna() & (frame["value"] != 0)]
    frame = frame.reset_index(drop=True)
    unit = units.pop() if len(units) == 1 else None
    return StatisticsFrame(
        frame=frame,
        unit=unit,
        dimensions=tuple(c for c in frame.columns if c != "value"),
    )


def compute_on_record(query: StatisticsQuery, sql: RecordSQL) -> StatisticsFrame:
    """`query` over one already open record, so several metrics share one open.

    `query.networks` names the single network (any label); the frame carries
    no `network` column, as for a one-network `compute_statistics`.
    """
    spec = _spec_of(query)
    if len(query.networks) != 1:
        msg = "compute_on_record takes a single-network query"
        raise ValueError(msg)
    frame, unit = _compute_record(query, spec, sql)
    return _finish(query, [frame.assign(network=query.networks[0])], {unit})


def compute_statistics(
    query: StatisticsQuery, records: Sequence[Path]
) -> StatisticsFrame:
    """Compute `query`, `records` aligned with `query.networks`."""
    spec = _spec_of(query)
    if len(records) != len(query.networks):
        msg = "records must be aligned with query.networks"
        raise ValueError(msg)

    frames: list[pd.DataFrame] = []
    units: set[str | None] = set()
    for network, path in zip(query.networks, records, strict=True):
        with record_sql(path) as sql:
            frame, unit = _compute_record(query, spec, sql)
        units.add(unit)
        frames.append(frame.assign(network=network))
    return _finish(query, frames, units)
