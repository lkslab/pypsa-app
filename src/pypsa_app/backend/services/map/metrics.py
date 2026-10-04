"""The map lens' capacity metrics, per bus/carrier and per transmission branch.

A thin adapter over the statistics engine (`compute_on_record`): every number
is the engine's, for the same query asked of the statistics endpoint. The
adapter only chooses the queries and shapes the answers into `MapMetrics`.

Vocabulary. `X` is the resolved bus carrier, `T(X)` its transmission carriers
(the own carrier of a branch with more than one port on an `X` bus, a type
with no `carrier` attribute never contributing one). The bus table asks each
metric with `bus_carrier=X` grouped by `(bus, carrier)`, drops `T(X)` and sums
over component, the expanded gate having been applied per component by the
engine. The branch table asks the same metrics of the branch types at their
first port, grouped by `(name, carrier)`, restricted to the transmission
branches of `X`; a transmission branch whose port 0 is off `X` is dropped
(pypsa's own rule, not the earlier two-ports-on-`X` listing).
A multi-period or stochastic record is refused (`support`).
"""

from __future__ import annotations

from functools import reduce
from typing import TYPE_CHECKING, Literal, TypedDict, Unpack

import pandas as pd

from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.services.statistics.assets import transmission_branches
from pypsa_app.backend.services.statistics.engine import compute_on_record
from pypsa_app.backend.services.statistics.geo import (
    UnknownBusCarrierError,
    resolve_bus_carrier,
)
from pypsa_app.backend.services.statistics.query import (
    SnapshotWindow,
    StatisticsFilters,
    StatisticsQuery,
)
from pypsa_app.backend.services.statistics.support import (
    RESULT_OUTPUTS,
    UNITS,
    require_flat_record,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL

__all__ = [
    "BRANCH_TYPES",
    "EngineOptions",
    "MapBranchMetrics",
    "MapBusMetrics",
    "MapMetrics",
    "UnknownBusCarrierError",
    "bus_energy_unit",
    "engine_frame",
    "network_map_metrics",
    "resolve_carrier",
    "transmission_carriers",
]

# The branch types the map draws, in pypsa's own spelling.
BRANCH_TYPES = ["Line", "Link", "Transformer"]

_NETWORK = "record"


class MapBusMetrics(TypedDict):
    bus: list[str]
    carrier: list[str]
    installed_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None
    capex: list[float | None] | None


class MapBranchMetrics(TypedDict):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    nominal_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None


class MapMetrics(TypedDict):
    carrier: str | None
    has_results: bool
    units: dict[str, str]
    transmission_carriers: list[str]
    buses: MapBusMetrics
    branches: MapBranchMetrics


class EngineOptions(TypedDict, total=False):
    """What the map and plots ask of the engine: `StatisticsQuery`'s own options."""

    groupby: list[str]
    bus_carrier: str
    components: list[str]
    carrier: str | list[str]
    at_port: int
    groupby_time: Literal["sum", "mean", "none"]
    step: Literal["M", "W", "D", "snapshot"] | None
    start: datetime | None
    end: datetime | None
    weighting: Literal["load", "time"]
    drop_zero: bool


_FILTERS = ("bus_carrier", "carrier", "at_port", "components")
_TIME_BOUNDS = ("start", "end")


def engine_frame(
    sql: RecordSQL, metric: str, **options: Unpack[EngineOptions]
) -> tuple[pd.DataFrame, str | None]:
    """The engine's `(frame, unit)` for `metric` over the open record `sql`.

    The frame holds one column per dimension then `value`. A window is dropped
    on a record whose snapshots are not timestamps, where it never applies.
    """
    raw = dict(options)
    bounds = {name: raw.pop(name, None) for name in _TIME_BOUNDS}
    filters = {name: raw.pop(name) for name in _FILTERS if name in raw}
    window = None
    if any(v is not None for v in bounds.values()) and sql.snapshot_is_timestamp:
        window = SnapshotWindow(start=bounds["start"], end=bounds["end"])
    query = StatisticsQuery.model_validate(
        {
            "metric": metric,
            "networks": [_NETWORK],
            "filters": StatisticsFilters(**filters),
            "window": window,
            **raw,
        }
    )
    answer = compute_on_record(query, sql)
    return answer.frame, answer.unit


def bus_energy_unit(sql: RecordSQL, resolved: str, default: str = "MWh") -> str:
    """The unit of the `X` buses, blank units ignored; `default` when none or mixed.

    The engine keeps pypsa's rule (a blank unit counts as a unit of its own);
    the map and plots display the one real unit a blank is mixed with.
    """
    buses = sql.query(
        f"SELECT DISTINCT unit FROM {sql.static('Bus')} WHERE carrier = $carrier",  # noqa: S608
        {"carrier": resolved},
    )
    units = {u for u in buses["unit"].dropna() if u}
    return units.pop() if len(units) == 1 else default


def resolve_carrier(sql: RecordSQL, requested: str | None) -> str | None:
    """`X`, the bus carrier asked for or the default one.

    `None` for a record with no buses or no bus carrier at all. Raises
    `UnknownBusCarrierError` when `requested` names no bus carrier.
    """
    if "Bus" not in sql.components:
        return None
    # The view name is our own `static_Bus`, never request input.
    buses = sql.query(f"SELECT carrier FROM {sql.static('Bus')}")  # noqa: S608
    names = sorted(buses["carrier"].dropna().unique())
    if not names:
        return None
    return resolve_bus_carrier(names, requested)


def transmission_carriers(sql: RecordSQL, resolved: str) -> list[str]:
    """`T(X)`: the own carriers of the transmission branches of `X`.

    A type with no `carrier` attribute at all (a `Transformer`) never
    contributes one, nor does a branch whose carrier is unset (NULL or blank).
    """
    branches = transmission_branches(sql, resolved)
    has_carrier = {
        c: "carrier" in sql.static_columns(c) for c in branches["component"].unique()
    }
    kept = branches[branches["component"].map(has_carrier).astype(bool)]
    return sorted(c for c in kept["carrier"].dropna().unique() if c)


def network_map_metrics(record_path: Path, bus_carrier: str | None) -> MapMetrics:
    """Capacity statistics for one bus carrier of the record at `record_path`.

    `bus_carrier=None` resolves to AC when the record has AC buses, else the
    first carrier by name. Raises `UnknownBusCarrierError` when `bus_carrier`
    is given and no bus carries it. A record with no buses returns the empty
    payload.

    Results-only columns (`optimal_capacity`, `expanded_capacity`, `capex`) are
    filled from the engine when `has_results` is true, `None` otherwise.
    """
    with record_sql(record_path) as sql:
        require_flat_record(sql)
        has_results = bool(sql.outputs & RESULT_OUTPUTS)
        resolved = resolve_carrier(sql, bus_carrier)
        if resolved is None:
            return _empty_metrics()
        carriers = transmission_carriers(sql, resolved)
        return MapMetrics(
            carrier=resolved,
            has_results=has_results,
            units=UNITS,
            transmission_carriers=carriers,
            buses=_bus_metrics(sql, resolved, carriers, has_results=has_results),
            branches=_branch_metrics(sql, resolved, has_results=has_results),
        )


def _empty_metrics() -> MapMetrics:
    return MapMetrics(
        carrier=None,
        has_results=False,
        units=UNITS,
        transmission_carriers=[],
        buses=MapBusMetrics(
            bus=[],
            carrier=[],
            installed_capacity=[],
            optimal_capacity=None,
            expanded_capacity=None,
            capex=None,
        ),
        branches=MapBranchMetrics(
            name=[],
            component=[],
            carrier=[],
            nominal_capacity=[],
            optimal_capacity=None,
            expanded_capacity=None,
        ),
    )


def bus_side(
    sql: RecordSQL,
    metric: str,
    resolved: str,
    carriers: list[str],
    groupby: list[str],
) -> pd.DataFrame:
    """The engine's `metric` on `X`, `T(X)` dropped, summed over component.

    Columns `groupby` then `value`.
    """
    frame, _unit = engine_frame(sql, metric, bus_carrier=resolved, groupby=groupby)
    frame = frame[~frame["carrier"].isin(carriers)] if "carrier" in groupby else frame
    return frame.groupby(groupby, dropna=False, as_index=False)["value"].sum()


def _bus_metrics(
    sql: RecordSQL, resolved: str, carriers: list[str], *, has_results: bool
) -> MapBusMetrics:
    keys = ["bus", "carrier"]
    names = (
        ["installed_capacity", "optimal_capacity", "expanded_capacity", "capex"]
        if has_results
        else ["installed_capacity"]
    )
    parts = [
        bus_side(sql, name, resolved, carriers, keys).rename(columns={"value": name})
        for name in names
    ]
    table = reduce(lambda left, right: left.merge(right, on=keys, how="outer"), parts)
    table[names] = table[names].fillna(0.0)
    table = table[(table[names] != 0).any(axis=1)].sort_values(keys)

    def column(name: str) -> list[float | None] | None:
        return [clean_float(v) for v in table[name]] if has_results else None

    return MapBusMetrics(
        bus=list(table["bus"]),
        carrier=list(table["carrier"]),
        installed_capacity=[clean_float(v) for v in table["installed_capacity"]],
        optimal_capacity=column("optimal_capacity"),
        expanded_capacity=column("expanded_capacity"),
        capex=column("capex"),
    )


def branch_members(sql: RecordSQL, resolved: str) -> pd.DataFrame:
    """The transmission branches of `X`, one row per `(component, name)`."""
    members = transmission_branches(sql, resolved)
    return members[["component", "name"]].drop_duplicates()


def _branch_metrics(
    sql: RecordSQL, resolved: str, *, has_results: bool
) -> MapBranchMetrics:
    keys = ["component", "name", "carrier"]
    members = branch_members(sql, resolved)
    names = (
        ["installed_capacity", "optimal_capacity", "expanded_capacity"]
        if has_results
        else ["installed_capacity"]
    )
    parts = []
    for name in names:
        frame, _unit = engine_frame(
            sql,
            name,
            bus_carrier=resolved,
            groupby=["name", "carrier"],
            components=BRANCH_TYPES,
            at_port=0,
            drop_zero=False,
        )
        parts.append(frame.rename(columns={"value": name}))
    table = reduce(lambda left, right: left.merge(right, on=keys, how="outer"), parts)
    table = table.merge(members, on=["component", "name"], how="inner")
    table = table.sort_values(["component", "name"])

    def column(name: str) -> list[float | None] | None:
        return [clean_float(v) for v in table[name]] if has_results else None

    return MapBranchMetrics(
        name=list(table["name"]),
        component=list(table["component"]),
        carrier=[None if not v or pd.isna(v) else str(v) for v in table["carrier"]],
        nominal_capacity=[clean_float(v) for v in table["installed_capacity"]],
        optimal_capacity=column("optimal_capacity"),
        expanded_capacity=column("expanded_capacity"),
    )
