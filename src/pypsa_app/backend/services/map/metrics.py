"""The map lens' capacity metrics, per bus/carrier and per transmission branch.

A thin adapter over the statistics engine (`RecordReader.statistics`).
"""

from __future__ import annotations

from functools import reduce
from typing import TYPE_CHECKING, Literal, TypedDict, Unpack

import pandas as pd

from pypsa_app.backend.schemas.network import MapMetricsResponse
from pypsa_app.backend.services.map.catalog import UNITS
from pypsa_app.backend.services.map.geo import resolve_bus_carrier
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import SnapshotWindow, StatisticsFilters, StatisticsQuery, open_record

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader

__all__ = [
    "BRANCH_TYPES",
    "EngineOptions",
    "MapBranchMetrics",
    "MapBusMetrics",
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


class EngineOptions(TypedDict, total=False):
    """What the map and charts ask of the engine: `StatisticsQuery`'s own options."""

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
    reader: RecordReader, metric: str, **options: Unpack[EngineOptions]
) -> tuple[pd.DataFrame, str | None]:
    """The engine's `(frame, unit)` for `metric` over the open record `reader`.

    The frame holds one column per dimension then `value`. A window is dropped
    on a record whose snapshots are not timestamps, where it never applies.
    """
    raw = dict(options)
    bounds = {name: raw.pop(name, None) for name in _TIME_BOUNDS}
    filters = {name: raw.pop(name) for name in _FILTERS if name in raw}
    window = None
    if any(v is not None for v in bounds.values()) and reader.snapshot_is_timestamp:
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
    answer = reader.statistics(query)
    return answer.frame, answer.unit


def bus_energy_unit(reader: RecordReader, resolved: str, default: str = "MWh") -> str:
    """The unit of the `X` buses, blank units ignored, `default` when none or mixed.

    The engine counts a blank unit as a unit of its own, as pypsa does, while
    the map and charts show the one real unit a blank is mixed with.
    """
    buses = reader.static("Bus", ["carrier", "unit"])
    buses = buses[buses["carrier"] == resolved]
    units = {u for u in buses["unit"].dropna() if u}
    return units.pop() if len(units) == 1 else default


def resolve_carrier(reader: RecordReader, requested: str | None) -> str | None:
    """`X`, the bus carrier asked for or the default one.

    `None` for a record with no buses or no bus carrier at all. Raises
    `NotFoundError` when `requested` names no bus carrier.
    """
    if "Bus" not in reader.components:
        return None
    names = reader.carriers()
    if not names:
        return None
    return resolve_bus_carrier(names, requested)


def transmission_carriers(reader: RecordReader, resolved: str) -> list[str]:
    """`T(X)`: the own carriers of the transmission branches of `X`.

    A type with no `carrier` attribute at all (a `Transformer`) never
    contributes one, nor does a branch whose carrier is unset (NULL or blank).
    """
    branches = reader.transmission_branches(resolved)
    has_carrier = {
        c: "carrier" in reader.static_columns(c) for c in branches["component"].unique()
    }
    kept = branches[branches["component"].map(has_carrier).astype(bool)]
    return sorted(c for c in kept["carrier"].dropna().unique() if c)


def network_map_metrics(
    record_path: Path, bus_carrier: str | None
) -> MapMetricsResponse:
    """Capacity statistics for one bus carrier of the record at `record_path`.

    `bus_carrier=None` resolves to AC when the record has AC buses, else the
    first carrier by name. Raises `NotFoundError` when `bus_carrier`
    is given and no bus carries it. A record with no buses returns the empty
    payload.

    Results-only columns (`optimal_capacity`, `expanded_capacity`, `capex`) are
    filled from the engine when `has_results` is true, `None` otherwise.
    """
    with open_record(record_path) as reader:
        reader.require_flat()
        has_results = reader.has_results
        resolved = resolve_carrier(reader, bus_carrier)
        if resolved is None:
            return _empty_metrics()
        carriers = transmission_carriers(reader, resolved)
        return MapMetricsResponse(
            carrier=resolved,
            has_results=has_results,
            units=UNITS,
            transmission_carriers=carriers,
            buses=_bus_metrics(reader, resolved, carriers, has_results=has_results),
            branches=_branch_metrics(reader, resolved, has_results=has_results),
        )


def _empty_metrics() -> MapMetricsResponse:
    return MapMetricsResponse(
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
    reader: RecordReader,
    metric: str,
    resolved: str,
    carriers: list[str],
    groupby: list[str],
) -> pd.DataFrame:
    """The engine's `metric` on `X`, `T(X)` dropped, summed over component.

    Columns `groupby` then `value`.
    """
    frame, _unit = engine_frame(reader, metric, bus_carrier=resolved, groupby=groupby)
    frame = frame[~frame["carrier"].isin(carriers)] if "carrier" in groupby else frame
    return frame.groupby(groupby, dropna=False, as_index=False)["value"].sum()


def _bus_metrics(
    reader: RecordReader, resolved: str, carriers: list[str], *, has_results: bool
) -> MapBusMetrics:
    keys = ["bus", "carrier"]
    names = (
        ["installed_capacity", "optimal_capacity", "expanded_capacity", "capex"]
        if has_results
        else ["installed_capacity"]
    )
    parts = [
        bus_side(reader, name, resolved, carriers, keys).rename(columns={"value": name})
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


def branch_members(reader: RecordReader, resolved: str) -> pd.DataFrame:
    """The transmission branches of `X`, one row per `(component, name)`."""
    members = reader.transmission_branches(resolved)
    return members[["component", "name"]].drop_duplicates()


def _branch_metrics(
    reader: RecordReader, resolved: str, *, has_results: bool
) -> MapBranchMetrics:
    keys = ["component", "name", "carrier"]
    members = branch_members(reader, resolved)
    names = (
        ["installed_capacity", "optimal_capacity", "expanded_capacity"]
        if has_results
        else ["installed_capacity"]
    )
    parts = []
    for name in names:
        frame, _unit = engine_frame(
            reader,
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
