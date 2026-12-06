"""The chart catalogue: which charts a record's profile can draw, and how.

Pure over the profile: it opens no record and reads no frame.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.schemas.charts import (
    CapacityMapChart,
    CapacityMapQuery,
    CostTreemapChart,
    DispatchChart,
    DispatchQuery,
    DurationMarks,
    SankeyChart,
    StatisticsChart,
)
from recordstats import SnapshotWindow, StatisticsFilters, StatisticsParams

if TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.schemas.catalogue import RecordProfile, SkipReason
    from pypsa_app.backend.schemas.charts import ChartDefinition

# Panels a facet may have, and the series a balance keeps before folding.
MAX_PANELS = 9
FOLD = 12
# Rows a dispatch chart may return, pinned to `limits.MAX_ROWS` by a test.
MAX_ROWS = 100_000
_WEEK = timedelta(days=7)
_DAY_HOURS = 24
_WEEKLY_FROM = timedelta(days=28)
_DAILY_FROM = timedelta(days=3)


@dataclass(frozen=True)
class Entry:
    """One catalogue entry: its identity, what it answers and how it is built."""

    slug: str
    title: str
    role: str
    build: Callable[[RecordProfile, str], ChartDefinition | SkipReason]


def loaded_carriers(profile: RecordProfile) -> list[str]:
    """The non-mass bus carriers with a load, in profile order."""
    return [b.name for b in profile.bus_carriers if not b.mass and b.load > 0]


def _statistics(
    network: str,
    form: str,
    facet: str | None = None,
    fold: int | None = None,
    marks: DurationMarks | None = None,
    **query: Any,
) -> StatisticsChart:
    return StatisticsChart(
        source="statistics",
        form=form,
        query=StatisticsParams(**query),
        networks=[network],
        facet=facet,
        fold=fold,
        marks=marks,
    )


def _too_many_periods(profile: RecordProfile) -> bool:
    return profile.multi_period and len(profile.periods) > MAX_PANELS


def _period_facet(profile: RecordProfile) -> str | None:
    return "period" if profile.multi_period else None


def _daily_or_finer(profile: RecordProfile) -> bool:
    """Whether snapshots are timestamped and weigh at most a day each."""
    if profile.snapshot_start is None:
        return False
    return profile.weighted_hours / profile.snapshot_count <= _DAY_HOURS


def _balance(
    profile: RecordProfile,
    network: str,
    form: str,
    **query: Any,
) -> ChartDefinition | SkipReason:
    """An energy balance by carrier, faceted per bus carrier or period."""
    if profile.electricity is None:
        return "NO_ELECTRICITY"
    if _too_many_periods(profile):
        return "TOO_MANY_PERIODS"
    loaded = loaded_carriers(profile)
    coupled = not profile.multi_period and 1 < len(loaded) <= MAX_PANELS
    if coupled:
        groupby = ["carrier", "bus_carrier"]
        filters = StatisticsFilters(bus_carrier=loaded)
        facet: str | None = "bus_carrier"
    else:
        groupby = ["carrier"]
        filters = StatisticsFilters(bus_carrier=profile.electricity)
        facet = _period_facet(profile)
    return _statistics(
        network,
        form,
        facet=facet,
        fold=FOLD,
        metric="energy_balance",
        groupby=groupby,
        filters=filters,
        **query,
    )


def _first_week(
    start: datetime, end: datetime, step: timedelta | None
) -> SnapshotWindow | None:
    """The first full Monday-to-Monday week of snapshots, None when there is none."""
    step = step or timedelta(0)
    midnight = datetime.combine(start.date(), datetime.min.time(), start.tzinfo)
    if midnight < start:
        midnight += timedelta(days=1)
    monday = midnight + timedelta(days=(7 - midnight.weekday()) % 7)
    on_grid = not step or (monday - start) % step == timedelta(0)
    if not on_grid or monday + _WEEK > end + step:
        return None
    return SnapshotWindow(start=monday, end=monday + _WEEK)


def _energy_flows(profile: RecordProfile, network: str) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.multi_period:
        return "ONE_TOTAL"
    return SankeyChart(source="sankey", networks=[network])


def _emissions(profile: RecordProfile, network: str) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.atmosphere is None and not profile.emission_factors:
        return "NO_EMISSIONS"
    if _too_many_periods(profile):
        return "TOO_MANY_PERIODS"
    return _statistics(
        network,
        "bar",
        facet=_period_facet(profile),
        metric="emissions",
        groupby=["carrier"],
    )


def _balance_week(profile: RecordProfile, network: str) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.snapshot_start is None:
        return "NO_TIME_AXIS"
    if _too_many_periods(profile):
        return "TOO_MANY_PERIODS"
    if profile.multi_period or not _daily_or_finer(profile):
        return "NO_WEEK"
    window = None
    if (
        profile.horizon is not None
        and profile.horizon >= _WEEK
        and profile.snapshot_end is not None
    ):
        window = _first_week(
            profile.snapshot_start, profile.snapshot_end, profile.snapshot_step
        )
        if window is None:
            return "NO_WEEK"
    return _balance(
        profile,
        network,
        "area",
        groupby_time="none",
        window=window,
    )


def _balance_horizon(
    profile: RecordProfile, network: str
) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if not _daily_or_finer(profile):
        return _balance(profile, network, "bar", groupby_time="sum")
    horizon = profile.horizon
    assert horizon is not None  # noqa: S101 - a timestamped axis always has a horizon
    if horizon >= _WEEKLY_FROM:
        step = "W"
    elif horizon >= _DAILY_FROM:
        step = "D"
    else:
        step = "snapshot"
    return _balance(profile, network, "area", groupby_time="mean", step=step)


def _cost_treemap(profile: RecordProfile, network: str) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.multi_period:
        return "ONE_TOTAL"
    return CostTreemapChart(source="cost_treemap", networks=[network])


def _commodity_prices(
    profile: RecordProfile, network: str
) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    loaded = loaded_carriers(profile)
    if not loaded:
        return "NO_LOAD"
    if _too_many_periods(profile):
        return "TOO_MANY_PERIODS"
    return _statistics(
        network,
        "bar",
        facet=_period_facet(profile),
        metric="prices",
        groupby=["bus_carrier"],
        weighting="load",
        filters=StatisticsFilters(bus_carrier=loaded),
    )


def _price_duration(
    profile: RecordProfile, network: str
) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.electricity is None:
        return "NO_ELECTRICITY"
    # No load test: a sector model loads electricity on `low voltage`, and the
    # load weighting reads every withdrawal from the bus, not loads alone.
    if _too_many_periods(profile):
        return "TOO_MANY_PERIODS"
    return _statistics(
        network,
        "duration_curve",
        facet=_period_facet(profile),
        marks=DurationMarks(mean=True, above=[100], below=[10]),
        metric="prices",
        groupby=["bus_carrier"],
        weighting="load",
        filters=StatisticsFilters(bus_carrier=profile.electricity),
        step="snapshot",
    )


def _capacity_map(profile: RecordProfile, network: str) -> ChartDefinition | SkipReason:
    if not profile.solved:
        return "UNSOLVED"
    if profile.multi_period:
        return "ONE_TOTAL"
    if profile.electricity is None:
        return "NO_ELECTRICITY"
    return CapacityMapChart(
        source="capacity_map",
        networks=[network],
        query=CapacityMapQuery(
            metric="optimal_capacity", bus_carrier=profile.electricity
        ),
    )


def _dispatch(
    profile: RecordProfile, network: str, form: str
) -> ChartDefinition | SkipReason:
    """Storage or generator dispatch over one flat, timestamped, solved record."""
    if not profile.solved:
        return "UNSOLVED"
    if profile.snapshot_start is None:
        return "NO_TIME_AXIS"
    if profile.multi_period or profile.stochastic:
        return "NOT_FLAT"
    storage = form == "storage"
    if not (profile.storage_carriers if storage else profile.generator_carriers):
        return "NO_STORAGE" if storage else "NO_GENERATOR"
    if profile.snapshot_count * (2 if storage else 1) > MAX_ROWS:
        return "TOO_MANY_SNAPSHOTS"
    return DispatchChart(
        source="dispatch",
        form=form,
        networks=[network],
        query=DispatchQuery(),
    )


def _storage_dispatch(
    profile: RecordProfile, network: str
) -> ChartDefinition | SkipReason:
    return _dispatch(profile, network, "storage")


def _generator_dispatch(
    profile: RecordProfile, network: str
) -> ChartDefinition | SkipReason:
    return _dispatch(profile, network, "generator")


ENTRIES: tuple[Entry, ...] = (
    Entry(
        "energy-flows",
        "Energy flows",
        "Where the energy comes from, where it goes and what is lost on the way.",
        _energy_flows,
    ),
    Entry(
        "emissions",
        "Emissions",
        "Which carriers emit the CO₂ of the system, and which remove it.",
        _emissions,
    ),
    Entry(
        "balance-week",
        "Balance, first full week",
        "How supply and demand are matched hour by hour over one typical week.",
        _balance_week,
    ),
    Entry(
        "balance-horizon",
        "Balance over the horizon",
        "How the supply mix and demand evolve across the whole horizon.",
        _balance_horizon,
    ),
    Entry(
        "cost-treemap",
        "System cost",
        "What the system costs and which carriers the money goes to.",
        _cost_treemap,
    ),
    Entry(
        "commodity-prices",
        "Commodity prices",
        "What each energy carrier is worth at its buses, weighted by load.",
        _commodity_prices,
    ),
    Entry(
        "price-duration",
        "Electricity price duration",
        "How often the electricity price is high or low, and what it averages.",
        _price_duration,
    ),
    Entry(
        "storage-dispatch",
        "Storage dispatch and state of charge",
        "When storage charges and discharges, and how full it is over time.",
        _storage_dispatch,
    ),
    Entry(
        "generator-dispatch",
        "Generator dispatch",
        "How one generator runs against its capacity over time.",
        _generator_dispatch,
    ),
    Entry(
        "capacity-map",
        "Capacity map",
        "Where the optimised capacity sits, by carrier, across the network.",
        _capacity_map,
    ),
)


def catalogue(profile: RecordProfile, network: str) -> list[CatalogueEntry]:
    """Every entry over `profile`, drawn or skipped, in display order."""
    entries = []
    for entry in ENTRIES:
        built = entry.build(profile, network)
        head = {"slug": entry.slug, "title": entry.title, "role": entry.role}
        if isinstance(built, str):
            entries.append(CatalogueEntry(**head, skipped=built))
        else:
            entries.append(CatalogueEntry(**head, definition=built))
    return entries
