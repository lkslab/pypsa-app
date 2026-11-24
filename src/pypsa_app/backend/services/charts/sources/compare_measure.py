"""Measuring one member of a comparison as rows of carrier, bus carrier and sector."""

from __future__ import annotations

import dataclasses
import itertools
import math
from typing import TYPE_CHECKING, Final, Literal

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.aggregate import UNASSIGNED
from pypsa_app.backend.services.charts.currency import letter_currency
from pypsa_app.backend.services.charts.encoding import VALUE, zero_noise
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.sectors import member_sector
from recordstats import (
    CAPACITY_METRICS,
    METRICS,
    StatisticsFilters,
    StatisticsQuery,
    compute_statistics,
    open_record,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.catalogue import RecordProfile
    from pypsa_app.backend.schemas.charts import CompareQuery
    from recordstats import Metric, SnapshotWindow

__all__ = [
    "CAPITAL",
    "OPERATIONAL",
    "Measured",
    "Member",
    "measure",
    "measure_query",
    "members_of",
    "ordinal",
    "require_same_unit",
]

CAPITAL: Final = "capital"
OPERATIONAL: Final = "operational"
SECTOR: Final = "sector"
_HORIZONS: Final = "planning_horizons"
Time = Literal["total", "snapshot", "month"]


@dataclasses.dataclass(frozen=True)
class Member:
    """One compared network: its id, record, profile, measured period and horizon."""

    id: str
    record: Path
    profile: RecordProfile
    period: int | None
    horizon: int | None


@dataclasses.dataclass
class Measured:
    """One member's measure: tidy rows, the engine's unit and notes."""

    rows: pd.DataFrame
    unit: str | None = None
    notes: list[str] = dataclasses.field(default_factory=list)
    ran: bool = True
    engine_notes: list[str] = dataclasses.field(default_factory=list)


def members_of(
    records: Sequence[Path], network_ids: Sequence[str], period: int | None
) -> list[Member]:
    """The members in the order given, each at `period` or its last one."""
    members = []
    for record, network_id in zip(records, network_ids, strict=True):
        profile = record_profile(record)
        chosen = _period(profile, network_id, period)
        members.append(
            Member(
                id=network_id,
                record=record,
                profile=profile,
                period=chosen,
                horizon=_horizon(record, chosen),
            )
        )
    return members


def _period(profile: RecordProfile, network_id: str, asked: int | None) -> int | None:
    if not profile.multi_period:
        return None
    if asked is None:
        return profile.periods[-1]
    if asked not in profile.periods:
        msg = f"{network_id} has no investment period {asked}"
        raise UnprocessableError(msg)
    return asked


def _horizon(record: Path, period: int | None) -> int | None:
    """`meta["planning_horizons"]` (the last of a list), else the measured period."""
    with open_record(record) as reader:
        stated = reader.metadata().get(_HORIZONS)
    if isinstance(stated, list):
        stated = stated[-1] if stated else None
    if isinstance(stated, bool) or not isinstance(stated, int | float):
        return period
    return int(stated) if math.isfinite(stated) else period


def ordinal(members: Sequence[Member]) -> bool:
    """True when every horizon is set and they rise strictly in member order."""
    horizons = [m.horizon for m in members]
    if any(h is None for h in horizons):
        return False
    rising = [h for h in horizons if h is not None]
    return all(a < b for a, b in itertools.pairwise(rising))


def require_same_unit(units: dict[str, str | None], records: dict[str, Path]) -> None:
    """The one unit every member states, 422 naming two that differ."""
    lettered = {
        member: letter_currency(unit, [records[member]])
        for member, unit in units.items()
    }
    distinct = list(dict.fromkeys(lettered.values()))
    if len(distinct) > 1:
        first, second = distinct[:2]
        msg = (
            f"the members measure different units: {first or 'none'} and "
            f"{second or 'none'}; compare members that share a unit and currency"
        )
        raise UnprocessableError(msg)


def _bus_carriers(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    return [value] if isinstance(value, str) else list(value)


def measure_query(
    member: Member, query: CompareQuery, time: Time = "total"
) -> Measured:
    """`member`'s statistic as `query` asks, split by cost type when it says so."""
    return measure(
        member,
        query.metric,
        carrier=query.carrier,
        bus_carrier=query.bus_carrier,
        components=query.components,
        sector=query.sector,
        direction=query.direction,
        storage=query.storage,
        window=query.window,
        cost_type=query.by == "cost_type",
        time=time,
    )


def measure(  # noqa: PLR0913 one engine call's knobs, all keyword-only
    member: Member,
    metric: Metric,
    *,
    carrier: str | list[str] | None = None,
    bus_carrier: str | list[str] | None = None,
    components: Sequence[str] | None = None,
    sector: Sequence[str] | None = None,
    direction: str | None = None,
    storage: bool = False,
    window: SnapshotWindow | None = None,
    cost_type: bool = False,
    time: Time = "total",
) -> Measured:
    """One engine call (two for a cost split) at the member's period."""
    asked = _bus_carriers(bus_carrier)
    notes: list[str] = []
    if asked is not None:
        present = {b.name for b in member.profile.bus_carriers}
        notes = [f"{member.id} has no {name}" for name in asked if name not in present]
        asked = [name for name in asked if name in present]
        if not asked:
            return Measured(
                _empty(cost_type=cost_type, time=time), notes=notes, ran=False
            )
    if storage and metric not in CAPACITY_METRICS:
        msg = f"storage works on the capacity metrics, not {metric!r}"
        raise UnprocessableError(msg)
    calls: list[tuple[Metric, str | None]] = (
        [("capex", CAPITAL), ("opex", OPERATIONAL)] if cost_type else [(metric, None)]
    )
    frames: list[pd.DataFrame] = []
    unit: str | None = None
    engine_notes: list[str] = []
    for engine_metric, label in calls:
        frame, unit, more = _call(
            member,
            engine_metric,
            StatisticsFilters(
                carrier=carrier,
                bus_carrier=asked,
                components=None if components is None else list(components),
            ),
            direction=direction,
            storage=storage,
            window=window,
            time=time,
        )
        engine_notes.extend(more)
        frames.append(frame if label is None else frame.assign(cost_type=label))
    rows = pd.concat(frames, ignore_index=True)
    if unit is None and metric in ("supply", "withdrawal") and asked:
        units = {b.unit for b in member.profile.bus_carriers if b.name in asked}
        unit = units.pop() if len(units) == 1 else None
    if sector is not None:
        rows = rows[rows[SECTOR].isin(sector)].reset_index(drop=True)
    if metric == "emissions" and rows.empty:
        notes.append(f"{member.id} books no emissions")
    return Measured(rows, unit, notes, engine_notes=list(dict.fromkeys(engine_notes)))


def _empty(*, cost_type: bool, time: Time) -> pd.DataFrame:
    columns = ["carrier", "bus_carrier", SECTOR, VALUE]
    if cost_type:
        columns.insert(3, "cost_type")
    if time != "total":
        columns.insert(3, time)
    return pd.DataFrame({c: [] for c in columns})


def _groupby(metric: str) -> list[str] | None:
    if metric == "emissions":
        return ["carrier"]
    return ["bus_carrier"] if metric == "prices" else ["carrier", "bus_carrier"]


def _call(
    member: Member,
    metric: Metric,
    filters: StatisticsFilters,
    *,
    direction: str | None,
    storage: bool,
    window: SnapshotWindow | None,
    time: Time,
) -> tuple[pd.DataFrame, str | None, list[str]]:
    """The engine's frame for one member, summed over components."""
    options: dict[str, object] = {}
    if time == "snapshot":
        options["groupby_time"] = "none"
    if time == "month":
        options["step"] = "M"
    # pypsa's per-bus price series is not aggregated, so it takes no grouping
    groupby = None if metric == "prices" and time == "snapshot" else _groupby(metric)
    query = StatisticsQuery(
        metric=metric,
        networks=[member.id],
        groupby=groupby,
        filters=filters,
        window=window,
        storage=storage,
        direction=direction,
        **options,
    )
    result = compute_statistics(query, [member.record])
    data = zero_noise(result.frame)
    data = data[data[VALUE].notna() & (data[VALUE] != 0)].reset_index(drop=True)
    require_within_row_limit(len(data))
    if member.period is not None and "period" in data.columns:
        data = data[data["period"] == member.period]
    bus = filters.bus_carrier if isinstance(filters.bus_carrier, str) else None
    if bus is None and isinstance(filters.bus_carrier, list):
        bus = filters.bus_carrier[0] if len(filters.bus_carrier) == 1 else None
    return _tidy(data, metric, time, bus), result.unit, list(result.notes)


def _tidy(data: pd.DataFrame, metric: str, time: Time, bus: str | None) -> pd.DataFrame:
    """The engine frame in tidy columns, a per-bus price taking carrier `bus`."""
    time_col = {"total": None, "snapshot": "snapshot", "month": "step"}[time]
    data = data.copy()
    if "bus_carrier" not in data.columns:
        data["bus_carrier"] = bus
    if "carrier" not in data.columns:
        data["carrier"] = None
    keys = ["carrier", "bus_carrier", *([time_col] if time_col else [])]
    additive = METRICS[metric].additive
    grouped = data.groupby(keys, sort=False, dropna=False, as_index=False)[VALUE]
    data = grouped.sum(min_count=1) if additive else grouped.mean()
    for column in ("carrier", "bus_carrier"):
        data[column] = data[column].map(_named)
    if metric == "prices":
        data["carrier"] = data["bus_carrier"]
    data[SECTOR] = [
        member_sector(c, b)
        for c, b in zip(data["carrier"], data["bus_carrier"], strict=True)
    ]
    extra: list[str] = []
    if time == "snapshot":
        extra = ["snapshot"]
    elif time == "month":
        data["month"] = pd.to_datetime(data.pop("step")).dt.strftime("%b")
        extra = ["month"]
    return data[["carrier", "bus_carrier", SECTOR, *extra, VALUE]]


def _named(value: object) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return UNASSIGNED
    return str(value) or UNASSIGNED
