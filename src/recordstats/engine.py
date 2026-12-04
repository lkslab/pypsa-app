"""The statistics engine: one query in, one tidy frame out.

`compute_statistics` runs a `StatisticsQuery` against records, each under its
own `RecordReader`, and concatenates the per-network frames with a `network`
column. A metric is one entry of `METRICS`, a `MetricSpec` naming its pypsa
default grouping, the components it counts, its compute function and its unit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pandas as pd

from recordstats import capacity, costs, emissions, market, operation
from recordstats.assets import Computation, _create_buses, prepare
from recordstats.cache import open_record
from recordstats.query import COMPONENTS, StatisticsFrame, StatisticsQuery

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from recordstats.reader import RecordReader

__all__ = ["METRICS", "MetricSpec", "compute_on_reader", "compute_statistics"]


@dataclass(frozen=True)
class MetricSpec:
    """How the engine computes one metric.

    `name` is PyPSA's display name for the statistic. `compute` returns the
    tidy frame for one record, without `network`: `dimension_columns` then
    `value`, unfiltered. `unit` names the frame's unit for one record, `None`
    when it is not one thing.
    """

    name: str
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
    # A sum over assets or networks is meaningful.
    additive: bool = True
    # The metric reads solved outputs; false when installed values suffice.
    requires_results: bool = True
    # Values can be negative by meaning (flows, net revenue), not by error.
    signed: bool = False
    # Notes naming how the metric read this record, for the result's reader.
    notes: Callable[[Computation], tuple[str, ...]] = lambda _ctx: ()


_CAPACITY = {
    "installed_capacity": (capacity.installed_capacity, "Installed Capacity"),
    "optimal_capacity": (capacity.optimal_capacity, "Optimal Capacity"),
    "expanded_capacity": (capacity.expanded_capacity, "Expanded Capacity"),
}

_STATIC_COSTS = {
    "capex": (costs.capex, "Capital Expenditure"),
    "installed_capex": (costs.installed_capex, "Capital Expenditure Fixed"),
    "expanded_capex": (costs.expanded_capex, "Capital Expenditure Expanded"),
    "overnight_cost": (costs.overnight_cost, "Overnight Investment Cost"),
    "fom": (costs.fom, "Fixed O&M Cost"),
    "system_cost": (costs.system_cost, "System Cost"),
}

METRICS: dict[str, MetricSpec] = {
    **{
        key: MetricSpec(
            name=name,
            default_groupby=("carrier",),
            compute=fn,
            unit=capacity.capacity_unit,
            components=capacity.capacity_components,
            requires_results=key != "installed_capacity",
        )
        for key, (fn, name) in _CAPACITY.items()
    },
    **{
        key: MetricSpec(
            name=name,
            default_groupby=("carrier",),
            compute=fn,
            unit=costs.cost_unit,
            components=costs.static_cost_components,
            requires_results=key != "installed_capex",
        )
        for key, (fn, name) in _STATIC_COSTS.items()
    },
    "opex": MetricSpec(
        name="Operational Expenditure",
        default_groupby=("carrier",),
        compute=costs.opex,
        unit=costs.cost_unit,
        components=costs.opex_components,
    ),
    "energy_balance": MetricSpec(
        name="Energy Balance",
        default_groupby=("carrier", "bus_carrier"),
        compute=operation.energy_balance,
        unit=operation.energy_unit,
        at_port="all",
        signed=True,
    ),
    "emissions": MetricSpec(
        name="Emissions",
        default_groupby=("carrier",),
        compute=emissions.emissions,
        unit=emissions.emissions_unit,
        at_port="all",
        signed=True,
        notes=emissions.emissions_notes,
    ),
    "supply": MetricSpec(
        name="Supply",
        default_groupby=("carrier",),
        compute=operation.supply,
        unit=lambda _ctx: None,
        at_port="all",
    ),
    "withdrawal": MetricSpec(
        name="Withdrawal",
        default_groupby=("carrier",),
        compute=operation.withdrawal,
        unit=lambda _ctx: None,
        at_port="all",
    ),
    "transmission": MetricSpec(
        name="Transmission",
        default_groupby=("carrier",),
        compute=operation.transmission,
        unit=lambda _ctx: None,
        components=operation.transmission_components,
        at_port=0,
        defer_groupby_check=True,
        signed=True,
    ),
    "curtailment": MetricSpec(
        name="Curtailment",
        default_groupby=("carrier",),
        compute=operation.curtailment,
        unit=lambda _ctx: "MWh",
    ),
    "capacity_factor": MetricSpec(
        name="Capacity Factor",
        default_groupby=("carrier",),
        compute=operation.capacity_factor,
        unit=lambda _ctx: "p.u.",
        components=capacity.capacity_components,
        additive=False,
    ),
    "revenue": MetricSpec(
        name="Revenue",
        default_groupby=("carrier",),
        compute=market.revenue,
        unit=costs.cost_unit,
        at_port="all",
        signed=True,
    ),
    "market_value": MetricSpec(
        name="Market Value",
        default_groupby=("carrier",),
        compute=market.market_value,
        unit=market.market_value_unit,
        at_port="all",
        additive=False,
        signed=True,
    ),
    "prices": MetricSpec(
        name="Prices",
        default_groupby=None,
        compute=market.prices,
        unit=market.prices_unit,
        components=lambda _query: (),
        additive=False,
        signed=True,
    ),
}


def _with_at_port(query: StatisticsQuery, spec: MetricSpec) -> StatisticsQuery:
    """`query` with the metric's own `at_port` default filled in."""
    if spec.at_port is None or query.filters.at_port is not None:
        return query
    filters = query.filters.model_copy(update={"at_port": spec.at_port})
    return query.model_copy(update={"filters": filters})


def _compute_record(
    query: StatisticsQuery, spec: MetricSpec, reader: RecordReader
) -> tuple[pd.DataFrame, str | None, tuple[str, ...]]:
    """`query` over one open record: the unfiltered frame, its unit and notes."""
    ctx = prepare(
        reader,
        _with_at_port(query, spec),
        spec.components(query),
        spec.default_groupby,
        check_groupby=not spec.defer_groupby_check,
    )
    return spec.compute(ctx), spec.unit(ctx), spec.notes(ctx)


def _spec_of(query: StatisticsQuery) -> MetricSpec:
    spec = METRICS.get(query.metric)
    if spec is None:
        msg = f"the {query.metric} statistic is not implemented yet"
        raise NotImplementedError(msg)
    return spec


def _finish(
    query: StatisticsQuery,
    frames: list[pd.DataFrame],
    units: set[str | None],
    notes: Sequence[str] = (),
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
        notes=tuple(dict.fromkeys(notes)),
    )


def metric_unit(query: StatisticsQuery, reader: RecordReader) -> str | None:
    """The unit `query` would report over `reader`, without computing the frame."""
    spec = _spec_of(query)
    # Unit callables read only the query and `stat_buses`, so no `stat_ports`.
    _create_buses(reader)
    return spec.unit(
        Computation(
            reader,
            _with_at_port(query, spec),
            spec.components(query),
            None,
            frozenset(),
        )
    )


def compute_on_reader(query: StatisticsQuery, reader: RecordReader) -> StatisticsFrame:
    """`query` over one already open reader, so several metrics share one open.

    `query.networks` names the single network, under any label. The frame has
    no `network` column, as for a one-network `compute_statistics`.
    """
    spec = _spec_of(query)
    if len(query.networks) != 1:
        msg = "compute_on_reader takes a single-network query"
        raise ValueError(msg)
    frame, unit, notes = _compute_record(query, spec, reader)
    return _finish(query, [frame.assign(network=query.networks[0])], {unit}, notes)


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
    notes: list[str] = []
    for network, path in zip(query.networks, records, strict=True):
        with open_record(path) as reader:
            frame, unit, record_notes = _compute_record(query, spec, reader)
        units.add(unit)
        notes.extend(record_notes)
        frames.append(frame.assign(network=network))
    return _finish(query, frames, units, notes)
