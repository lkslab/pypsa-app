"""The plot catalogue: the thirteen result plots of #412 as data over the profile.

Each `Plot` says when it applies to a record and which chart definition draws
it there, both read off the `RecordProfile` alone (no record is opened), so
the same catalogue serves the corpus sweep, a Results tab and the assistant.
A plot that does not apply gives a reason, and `catalogue()` lists every plot
with its definition or that reason, in catalogue order.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import MAX_SERIES
from pypsa_app.backend.services.charts.compilers.facets import MAX_PANELS
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.sectors import OTHER
from pypsa_app.backend.services.charts.sources.dispatch import energy_storage_carriers
from pypsa_app.backend.services.charts.sources.statistics import SECTOR_FACET
from pypsa_app.backend.services.charts.technology_table import technology_table

if TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.schemas.charts import ChartDefinition, Source
    from pypsa_app.backend.services.charts.inputs.catalogue import InputPlot
    from pypsa_app.backend.services.charts.profile import (
        BusCarrierProfile,
        RecordProfile,
    )

# Why a plot does not apply to a record; the sheet and the tests match on these.
UNSOLVED: Final = "the network is not solved"
NO_ELECTRICITY: Final = "no electricity bus carrier"
NO_STORAGE: Final = "no storage carrier"
NO_GENERATOR: Final = "no generator carrier"
NO_LOAD: Final = "no bus carrier with a load"
ONE_PLACE: Final = "one electricity bus: a price map compares nothing"
NO_WEEK: Final = "snapshots stand for {hours:.0f} h each; no week to draw, see plot 5"
NO_EMISSIONS: Final = "no CO2 bus and no carrier with an emission factor"
ONE_TOTAL: Final = "several periods; this chart draws one total"
TOO_MANY_PERIODS: Final = f"more than {MAX_PANELS} periods; one panel per period"
NOT_BUILT: Final = "not built"
# A plot kept in the catalogue for its number and history but no longer drawn.
RETIRED: Final = "retired: the annual energy flows (02) show these flows"
NO_FAMILY: Final = "no two technologies of one family to compare"

# The series kept apart in an energy balance before the rest fold into Other.
BALANCE_SERIES: Final = 12
# The series a balance over every sector keeps before folding: one legend
# serves every panel, so the budget is the chart's whole.
SECTOR_BALANCE_SERIES: Final = MAX_SERIES - 1
# The price duration curve marks the shares above and below these, in EUR/MWh.
PRICE_HIGH: Final = 100.0
PRICE_LOW: Final = 10.0
# A snapshot standing for more than a day is a weighting, not a time axis.
_DAY_HOURS: Final = 24.0
_WEEK: Final = timedelta(days=7)
# Horizons from this many days average per day; from four weeks, per week.
_DAILY_FROM: Final = 3
_WEEKLY_FROM: Final = 4 * 7


type Definition = Callable[[RecordProfile, str], ChartDefinition]


@dataclass(frozen=True)
class Plot:
    """One catalogue plot: its number, name and role on #412, the source and
    form that draw it, and the rules over the profile."""

    number: int
    slug: str
    name: str
    role: str
    """One sentence on what the plot answers, the line the agent and the
    Results board show beside its name."""
    source: Source
    form: str
    applies: Callable[[RecordProfile], str | None]
    definition: Definition
    decides: tuple[str, ...] = ()
    """The query fields the decision model may set when the ranker puts the
    plot up (the paradigm-2 plots); the definition's own values are the
    baseline it falls back to without one."""


@dataclass(frozen=True)
class CatalogueEntry:
    """A plot with its definition for one record, or why it does not apply."""

    plot: Plot
    definition: ChartDefinition | None
    skipped: str | None


def catalogue(profile: RecordProfile, network: str) -> list[CatalogueEntry]:
    """Every plot in catalogue order with its definition over `network`, or
    the reason it does not apply to a record with `profile`."""
    entries: list[CatalogueEntry] = []
    for plot in PLOTS:
        reason = plot.applies(profile)
        definition = plot.definition(profile, network) if reason is None else None
        entries.append(CatalogueEntry(plot, definition, reason))
    return entries


# The rules.


def electricity_bus_carrier(profile: RecordProfile) -> BusCarrierProfile | None:
    """The bus carrier the electricity plots draw: a Power one, the one with
    the most buses, `AC` before another of equal size, loaded before unloaded.

    None when no energy bus carrier is in the Power sector.
    """
    candidates = [b for b in profile.bus_carriers if not b.mass]
    if not candidates:
        return None
    best = min(
        candidates,
        key=lambda b: (
            b.sector != "Power",
            -b.bus_count,
            b.name != "AC",
            not (b.load or 0) > 0,
            b.name,
        ),
    )
    return best if best.sector == "Power" else None


def sector_bus_carriers(profile: RecordProfile) -> dict[str, list[str]]:
    """The energy bus carriers of each sector that serves a load, in profile
    order: a sector that only supplies the others (fuels, with their vents
    and end-of-life settlements) shows in the panels of what it feeds, as
    their boilers, turbines and synthesis plants; mass and what no sector
    describes are left out."""
    by_sector: dict[str, list[str]] = {}
    loaded: set[str] = set()
    for b in profile.bus_carriers:
        sector = profile.bus_sector(b.name)
        if b.mass or sector == OTHER:
            continue
        by_sector.setdefault(sector, []).append(b.name)
        if (b.load or 0) > 0:
            loaded.add(sector)
    return {s: names for s, names in by_sector.items() if s in loaded}


def loaded_energy_bus_carriers(profile: RecordProfile) -> list[str]:
    """The energy bus carriers whose buses draw a load, in profile order."""
    return [b.name for b in profile.bus_carriers if not b.mass and (b.load or 0) > 0]


def snapshot_hours(profile: RecordProfile) -> float | None:
    """The hours one snapshot stands for on average, None without weightings."""
    if profile.weighted_hours is None or not profile.snapshot_count:
        return None
    return profile.weighted_hours / profile.snapshot_count


def _span(profile: RecordProfile) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    if profile.snapshot_start is None or profile.snapshot_end is None:
        return None
    return pd.Timestamp(profile.snapshot_start), pd.Timestamp(profile.snapshot_end)


def week_window(profile: RecordProfile) -> dict[str, str] | None:
    """The first full Monday-to-Monday week of the horizon as a statistics
    `window`, the horizon itself when it is shorter than a week, None when the
    snapshots are not a time axis a week can be cut from (positional, or
    standing for more than a day each)."""
    span = _span(profile)
    hours = snapshot_hours(profile)
    if span is None or hours is None or hours > _DAY_HOURS:
        return None
    first, last = span
    if last - first < _WEEK:
        return None
    monday = (first + pd.offsets.Week(weekday=0)).normalize()
    if first.weekday() == 0 and first == first.normalize():
        monday = first
    start = monday if monday + _WEEK <= last else first
    return {"start": start.isoformat(), "end": (start + _WEEK).isoformat()}


def coarse_step(profile: RecordProfile) -> str | None:
    """The step a whole-horizon series averages over: weekly means over a
    month or more, daily over three days or more, else every snapshot. None
    when the snapshots are weighted beyond a day: each then stands for its
    own stretch of the year and is drawn as it is."""
    span = _span(profile)
    hours = snapshot_hours(profile)
    if span is None or hours is None or hours > _DAY_HOURS:
        return None
    days = (span[1] - span[0]).days
    if days >= _WEEKLY_FROM:
        return "W"
    if days >= _DAILY_FROM:
        return "D"
    return "snapshot"


def period_facet(profile: RecordProfile) -> str | None:
    """`period` on a multi-period record, so a statistics plot draws one panel
    per period."""
    return "period" if profile.multi_period else None


def _periods_fit(profile: RecordProfile) -> str | None:
    if profile.multi_period and len(profile.periods) > MAX_PANELS:
        return TOO_MANY_PERIODS
    return None


def _solved(profile: RecordProfile) -> str | None:
    return None if profile.solved else UNSOLVED


def _first(*checks: str | None) -> str | None:
    return next((c for c in checks if c is not None), None)


# The applies rules.


def _emissions_applies(profile: RecordProfile) -> str | None:
    booked = profile.atmosphere is not None or bool(profile.emission_factors)
    return _first(_solved(profile), None if booked else NO_EMISSIONS)


def _balance_applies(profile: RecordProfile) -> str | None:
    return _first(
        _solved(profile),
        None if electricity_bus_carrier(profile) else NO_ELECTRICITY,
        _periods_fit(profile),
    )


def _week_applies(profile: RecordProfile) -> str | None:
    reason = _balance_applies(profile)
    if reason is not None:
        return reason
    hours = snapshot_hours(profile)
    if _span(profile) is None or hours is None or hours > _DAY_HOURS:
        return NO_WEEK.format(hours=hours or 0.0)
    return None


def _treemap_applies(profile: RecordProfile) -> str | None:
    return _first(_solved(profile), ONE_TOTAL if profile.multi_period else None)


def _prices_applies(profile: RecordProfile) -> str | None:
    return _first(
        _solved(profile),
        None if loaded_energy_bus_carriers(profile) else NO_LOAD,
        _periods_fit(profile),
    )


NO_TIME_AXIS: Final = "snapshots are not timestamps"


def _timed(profile: RecordProfile) -> str | None:
    return None if profile.snapshot_start is not None else NO_TIME_AXIS


def _storage_applies(profile: RecordProfile) -> str | None:
    return _first(
        _solved(profile),
        _timed(profile),
        None if energy_storage_carriers(profile) else NO_STORAGE,
    )


def _generator_applies(profile: RecordProfile) -> str | None:
    return _first(
        _solved(profile),
        _timed(profile),
        None if profile.generator_carriers else NO_GENERATOR,
    )


def _price_map_applies(profile: RecordProfile) -> str | None:
    elec = electricity_bus_carrier(profile)
    return _first(
        _solved(profile),
        ONE_TOTAL if profile.multi_period else None,
        NO_ELECTRICITY if elec is None else None,
        ONE_PLACE if elec is not None and elec.bus_count < 2 else None,  # noqa: PLR2004
    )


def _capacity_map_applies(profile: RecordProfile) -> str | None:
    return _first(_solved(profile), ONE_TOTAL if profile.multi_period else None)


def _capacity_map_definition(profile: RecordProfile, network: str) -> ChartDefinition:
    """Every sector's capacity for a sector-coupled model (its converters
    included), the plain map for a model of one sector."""
    sectors = {profile.bus_sector(b.name) for b in profile.bus_carriers}
    query = {"sector": ["all"]} if len(sectors) >= 2 else {}  # noqa: PLR2004
    return parse_definition("capacity_map", "capacity_map", query, [network])


def _not_built(_: RecordProfile) -> str | None:
    return NOT_BUILT


def _retired(_: RecordProfile) -> str | None:
    return RETIRED


def _technology_applies(profile: RecordProfile) -> str | None:
    return None if technology_table().comparable(profile.carriers) else NO_FAMILY


def _family_option(key: str) -> str:
    family = technology_table().families[key]
    return f"{family.title}: {family.description}"


def _family_options(profile: RecordProfile) -> dict[str, str]:
    return {
        key: _family_option(key)
        for key in technology_table().comparable(profile.carriers)
    }


# What each field a plot `decides` may be over a record, and what each value
# means, for the decision model to read.
_OPTIONS: Final[dict[str, Callable[[RecordProfile], dict[str, str]]]] = {
    "family": _family_options,
}


def decision_options(plot: Plot, profile: RecordProfile) -> dict[str, dict[str, str]]:
    """Per field `plot` decides, the values the decision model may pick over
    this record and what each means; a field with fewer than two is left to
    the definition's baseline."""
    out: dict[str, dict[str, str]] = {}
    for name in plot.decides:
        options = _OPTIONS[name](profile)
        if len(options) >= 2:  # noqa: PLR2004
            out[name] = options
    return out


# What each field an input plot `decides` may be with no record to narrow it.
_INPUT_OPTIONS: Final[dict[str, Callable[[], dict[str, str]]]] = {
    "family": lambda: {key: _family_option(key) for key in technology_table().families},
}


def input_decision_options(plot: InputPlot) -> dict[str, dict[str, str]]:
    """Per field input `plot` decides, every value the decision model may
    pick and what each means: no network says which apply."""
    return {name: _INPUT_OPTIONS[name]() for name in plot.decides}


# The definitions.


def _plain(source: Source, form: str) -> Definition:
    def definition(_: RecordProfile, network: str) -> ChartDefinition:
        return parse_definition(source, form, {}, [network])

    return definition


def _statistics(
    form: str, query: dict[str, Any], network: str, profile: RecordProfile
) -> ChartDefinition:
    return parse_definition("statistics", form, query, [network], period_facet(profile))


def _balance_query(profile: RecordProfile) -> dict[str, Any]:
    """The electricity balance by carrier; for a sector-coupled model of one
    period, the balance of every sector's bus carriers grouped by bus carrier
    too, which `_balance_facet` splits into a panel per sector."""
    if _balance_facet(profile) == SECTOR_FACET:
        return {
            "metric": "energy_balance",
            "groupby": ["carrier", "bus_carrier"],
            "filters": {
                "bus_carrier": [
                    c for names in sector_bus_carriers(profile).values() for c in names
                ]
            },
            "fold": SECTOR_BALANCE_SERIES,
        }
    elec = electricity_bus_carrier(profile)
    assert elec is not None  # applies() checked  # noqa: S101
    return {
        "metric": "energy_balance",
        "groupby": ["carrier"],
        "filters": {"bus_carrier": elec.name},
        "fold": BALANCE_SERIES,
    }


def _balance_facet(profile: RecordProfile) -> str | None:
    """A panel per period on a multi-period record, else per sector when the
    model couples two or more; the electricity bus alone otherwise."""
    facet = period_facet(profile)
    if facet is None and len(sector_bus_carriers(profile)) >= 2:  # noqa: PLR2004
        return SECTOR_FACET
    return facet


def _balance_definition(
    form: str, query: dict[str, Any], network: str, profile: RecordProfile
) -> ChartDefinition:
    return parse_definition(
        "statistics", form, query, [network], _balance_facet(profile)
    )


def _week_definition(profile: RecordProfile, network: str) -> ChartDefinition:
    query = {**_balance_query(profile), "groupby_time": "none"}
    window = week_window(profile)
    if window is not None and not profile.multi_period:
        query["window"] = window
    return _balance_definition("area", query, network, profile)


def _horizon_definition(profile: RecordProfile, network: str) -> ChartDefinition:
    query = _balance_query(profile)
    step = coarse_step(profile)
    if step is None or step == "snapshot":
        query["groupby_time"] = "none"
    else:
        query.update(groupby_time="mean", step=step)
    return _balance_definition("area", query, network, profile)


def _prices_definition(profile: RecordProfile, network: str) -> ChartDefinition:
    query = {
        "metric": "prices",
        "groupby": ["bus_carrier"],
        "filters": {"bus_carrier": loaded_energy_bus_carriers(profile)},
    }
    return _statistics("bar", query, network, profile)


def _duration_definition(profile: RecordProfile, network: str) -> ChartDefinition:
    elec = electricity_bus_carrier(profile)
    assert elec is not None  # applies() checked  # noqa: S101
    query = {
        "metric": "prices",
        "groupby": ["bus_carrier"],
        "filters": {"bus_carrier": elec.name},
        "groupby_time": "mean",
        "step": "snapshot",
        "marks": {"mean": True, "above": [PRICE_HIGH], "below": [PRICE_LOW]},
    }
    return _statistics("duration_curve", query, network, profile)


def _unbuilt(_: RecordProfile, __: str) -> ChartDefinition:
    msg = "the plot is not built"
    raise NotImplementedError(msg)


PLOTS: Final[tuple[Plot, ...]] = (
    Plot(
        1,
        "01-energy-flow-graph",
        "Energy flow between carriers",
        "Which carriers the network converts into which, and how much flows "
        "between them.",
        "conversion_graph",
        "conversion_graph",
        # Retired 2026-11-05: the sankey (02) draws the same flows more legibly,
        # and two plots of one thing cost the reader. The graph source stays
        # for the agent's own charts.
        _retired,
        _unbuilt,
    ),
    Plot(
        2,
        "02-annual-energy-flows",
        "Annual energy flows",
        "How much energy each carrier supplies over the year and where it ends up.",
        "sankey",
        "sankey",
        _solved,
        _plain("sankey", "sankey"),
    ),
    Plot(
        3,
        "03-emissions-by-source",
        "Emissions by source",
        "Which sources emit how much CO2 over the year, and what removes it.",
        "emissions",
        "emissions",
        _emissions_applies,
        _plain("emissions", "emissions"),
    ),
    Plot(
        4,
        "04-energy-balance-week",
        "Energy balance, one week",
        "How supply and demand balance hour by hour in one week, a panel per "
        "sector of a sector-coupled model.",
        "statistics",
        "area",
        _week_applies,
        _week_definition,
    ),
    Plot(
        5,
        "05-energy-balance-horizon",
        "Energy balance, whole horizon",
        "How the balance of supply and demand shifts across the whole horizon, "
        "a panel per sector of a sector-coupled model.",
        "statistics",
        "area",
        _balance_applies,
        _horizon_definition,
    ),
    Plot(
        6,
        "06-cost-treemap",
        "System cost treemap",
        "Where the system cost goes, by sector and technology.",
        "cost_treemap",
        "cost_treemap",
        _treemap_applies,
        _plain("cost_treemap", "cost_treemap"),
    ),
    Plot(
        7,
        "07-commodity-prices",
        "Commodity prices",
        "What each carrier costs on average where it is consumed.",
        "statistics",
        "bar",
        _prices_applies,
        _prices_definition,
    ),
    Plot(
        8,
        "08-fuel-prices",
        "Exogenous fuel prices",
        "What the model paid for the fuels it does not decide: oil, gas, coal, "
        "biomass, uranium.",
        "resource_map",
        "map",
        _not_built,
        _unbuilt,
    ),
    Plot(
        9,
        "09-price-duration-curve",
        "Electricity price duration curve",
        "How often electricity is cheap, expensive or at zero price over the year.",
        "statistics",
        "duration_curve",
        _balance_applies,
        _duration_definition,
    ),
    Plot(
        10,
        "10-price-by-region",
        "Electricity price by region",
        "Where electricity is expensive and where it is cheap across the model "
        "regions.",
        "price_map",
        "price_map",
        _price_map_applies,
        _plain("price_map", "price_map"),
    ),
    Plot(
        11,
        "11-technology-assumptions",
        "Technology assumptions",
        "What a few comparable technologies of the network were assumed to "
        "cost, how well they convert and what they emit, one trade-off at a time.",
        "technology_costs",
        "bar",
        _technology_applies,
        _plain("technology_costs", "bar"),
        decides=("family",),
    ),
    Plot(
        12,
        "12-storage-dispatch",
        "Storage dispatch and state of charge",
        "When storage charges and discharges, and how full it is over time.",
        "dispatch",
        "storage",
        _storage_applies,
        _plain("dispatch", "storage"),
    ),
    Plot(
        13,
        "13-generator-dispatch",
        "Generator dispatch",
        "How one generator runs against its capacity over time.",
        "dispatch",
        "generator",
        _generator_applies,
        _plain("dispatch", "generator"),
    ),
    Plot(
        14,
        "14-capacity-by-region",
        "Capacity by region",
        "How much of each technology stands in each model region, every sector "
        "of the model: where the wind and solar, the heat pumps, boilers and "
        "electrolysers are built.",
        "capacity_map",
        "capacity_map",
        _capacity_map_applies,
        _capacity_map_definition,
    ),
)
