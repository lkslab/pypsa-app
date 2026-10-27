"""The comparison catalogue: fixed plots that set 2 to 12 scenarios side by side.

The sibling of `catalogue.py` for a set of networks rather than one: each
`ComparePlot` says when it applies to the set and which `compare` definition
draws it, both read off the members' `RecordProfile`s alone (no record is
opened). The assistant changes a plot only through its query (the
`CompareQuery` fields), never its source, form or networks, so every
comparison it shows is one of these, adjusted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pypsa_app.backend.services.charts.catalogue import (
    electricity_bus_carrier,
    loaded_energy_bus_carriers,
    snapshot_hours,
)
from pypsa_app.backend.services.charts.definition import COMPARE_MAX, parse_definition

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.charts.profile import RecordProfile

# Why a comparison does not apply to a set; the sheet and the tests match on these.
TOO_FEW: Final = "fewer than two networks: nothing to compare"
TOO_MANY: Final = f"more than {COMPARE_MAX} networks: compare fewer at a time"
UNSOLVED: Final = "not every network is solved"
STOCHASTIC: Final = "a network holds scenarios of its own"
NO_EMISSIONS: Final = "a network books no emissions"
NO_ELECTRICITY: Final = "a network has no electricity bus carrier"
NO_STORAGE: Final = "no network has a storage carrier"
NO_GRID: Final = "no network has a line, a DC link or a pipeline"
NO_GENERATOR: Final = "no network has a generator"
NO_LOAD: Final = "a network has no loaded energy bus carrier"
ONE_SECTOR: Final = "every network is one sector: see the generation mix"
NO_HEAT: Final = "no network has a heat bus carrier"
NO_HYDROGEN: Final = "no network has a hydrogen bus carrier"
NO_TIME: Final = "a network's snapshots are not a time axis"

# The carriers that carry energy between places rather than convert it.
_GRID: Final = re.compile(
    r"^(AC|DC)$|pipeline|transmission|interconnector|HVDC|HVAC", re.IGNORECASE
)

type Query = Callable[[list[RecordProfile]], dict[str, Any]]


@dataclass(frozen=True)
class ComparePlot:
    """One comparison: its number and slug, its name and the question it
    answers, the form that draws it and the query, and when it applies."""

    number: int
    slug: str
    name: str
    role: str
    form: str
    query: Query
    applies: Callable[[list[RecordProfile]], str | None]


@dataclass(frozen=True)
class CompareEntry:
    """A comparison over one set: its definition, or why it does not apply."""

    plot: ComparePlot
    definition: ChartDefinition | None
    skipped: str | None


def order_networks(
    profiles: Sequence[RecordProfile], networks: Sequence[str]
) -> list[int]:
    """The order a set is compared in, as indices into `networks`: by planning
    horizon when every network names a different one, else as given (the run's
    own scenario order, the reference first)."""
    horizons = [p.horizon for p in profiles]
    if all(h is not None for h in horizons) and len(set(horizons)) == len(horizons):
        return sorted(range(len(networks)), key=lambda i: horizons[i] or 0)
    return list(range(len(networks)))


def comparisons(
    profiles: Sequence[RecordProfile], networks: Sequence[str]
) -> list[CompareEntry]:
    """Every comparison over `networks`, compared in the order given: its
    definition where it applies, else the reason."""
    members = list(profiles)
    common = _common(members)
    entries: list[CompareEntry] = []
    for plot in COMPARE_PLOTS:
        reason = common or plot.applies(members)
        if reason is not None:
            entries.append(CompareEntry(plot, None, reason))
            continue
        definition = parse_definition(
            "compare", plot.form, plot.query(members), list(networks)
        )
        entries.append(CompareEntry(plot, definition, None))
    return entries


def _common(members: list[RecordProfile]) -> str | None:
    if len(members) < 2:  # noqa: PLR2004 a comparison is of two or more
        return TOO_FEW
    if len(members) > COMPARE_MAX:
        return TOO_MANY
    if not all(p.solved for p in members):
        return UNSOLVED
    if any(p.stochastic for p in members):
        return STOCHASTIC
    return None


# The rules.


def _always(_members: list[RecordProfile]) -> str | None:
    return None


def _emissions(members: list[RecordProfile]) -> str | None:
    books = all(p.atmosphere is not None or p.emission_factors for p in members)
    return None if books else NO_EMISSIONS


def _electricity(members: list[RecordProfile]) -> str | None:
    found = all(electricity_bus_carrier(p) is not None for p in members)
    return None if found else NO_ELECTRICITY


def _storage(members: list[RecordProfile]) -> str | None:
    return None if any(p.storage_carriers for p in members) else NO_STORAGE


def _grid(members: list[RecordProfile]) -> str | None:
    return None if _grid_carriers(members) else NO_GRID


def _generators(members: list[RecordProfile]) -> str | None:
    return None if any(p.generator_carriers for p in members) else NO_GENERATOR


def _loads(members: list[RecordProfile]) -> str | None:
    found = all(loaded_energy_bus_carriers(p) for p in members)
    return None if found else NO_LOAD


def _sectors(members: list[RecordProfile]) -> str | None:
    def energy_sectors(p: RecordProfile) -> set[str]:
        return {b.sector or "" for b in p.bus_carriers if not b.mass}

    return None if any(len(energy_sectors(p)) > 1 for p in members) else ONE_SECTOR


def _timed(members: list[RecordProfile]) -> str | None:
    if reason := _electricity(members):
        return reason
    for p in members:
        if p.snapshot_start is None or snapshot_hours(p) is None:
            return NO_TIME
    return None


def _sector_buses(members: list[RecordProfile], sector: str) -> list[str]:
    """The energy bus carriers of `sector` across the set, in profile order."""
    return list(
        dict.fromkeys(
            b.name
            for p in members
            for b in p.bus_carriers
            if b.sector == sector and not b.mass
        )
    )


def _heat(members: list[RecordProfile]) -> str | None:
    return None if _sector_buses(members, "Heat") else NO_HEAT


def _hydrogen(members: list[RecordProfile]) -> str | None:
    return None if _sector_buses(members, "Hydrogen") else NO_HYDROGEN


# The queries.


def _fixed(query: dict[str, Any]) -> Query:
    return lambda _members: dict(query)


def _power(members: list[RecordProfile]) -> str | list[str]:
    """The electricity bus carrier(s) of the set: one name when they share it."""
    names = list(
        dict.fromkeys(
            b.name for p in members if (b := electricity_bus_carrier(p)) is not None
        )
    )
    return names[0] if len(names) == 1 else names


def _grid_carriers(members: list[RecordProfile]) -> list[str]:
    return sorted({c for p in members for c in p.carriers if _GRID.search(c)})


def _power_capacity(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "optimal_capacity",
        "by": "carrier",
        "bus_carrier": _power(members),
        "components": ["Generator", "StorageUnit", "Link"],
    }


def _grid_capacity(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "optimal_capacity",
        "by": "carrier",
        "carrier": _grid_carriers(members),
        "components": ["Line", "Link"],
    }


def _generation_mix(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "supply",
        "by": "carrier",
        "bus_carrier": _power(members),
        "relative": "share",
    }


def _mean_prices(members: list[RecordProfile]) -> dict[str, Any]:
    loaded = list(
        dict.fromkeys(c for p in members for c in loaded_energy_bus_carriers(p))
    )
    return {"metric": "prices", "by": "bus_carrier", "bus_carrier": loaded}


def _price_curves(members: list[RecordProfile]) -> dict[str, Any]:
    return {"metric": "prices", "by": "none", "bus_carrier": _power(members)}


def _monthly_prices(members: list[RecordProfile]) -> dict[str, Any]:
    return {**_price_curves(members), "curve": "monthly"}


def _heat_mix(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "supply",
        "by": "carrier",
        "bus_carrier": _sector_buses(members, "Heat"),
        "relative": "share",
    }


def _hydrogen_balance(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "energy_balance",
        "by": "carrier",
        "bus_carrier": _sector_buses(members, "Hydrogen"),
    }


def _market_values(members: list[RecordProfile]) -> dict[str, Any]:
    return {
        "metric": "market_value",
        "by": "carrier",
        "bus_carrier": _power(members),
        "components": ["Generator", "StorageUnit"],
    }


COMPARE_PLOTS: Final[tuple[ComparePlot, ...]] = (
    ComparePlot(
        1,
        "c01-total-system-cost",
        "Total system cost",
        "What each scenario costs in all, split into capital and operational cost.",
        "stacked",
        _fixed({"metric": "system_cost", "by": "cost_type"}),
        _always,
    ),
    ComparePlot(
        2,
        "c02-system-cost-by-sector",
        "System cost by sector",
        "Where each scenario spends its system cost, sector by sector.",
        "stacked",
        _fixed({"metric": "system_cost", "by": "sector"}),
        _always,
    ),
    ComparePlot(
        3,
        "c03-system-cost-change",
        "Change in system cost",
        "How each scenario's cost differs from the reference, and in which sectors.",
        "delta",
        _fixed({"metric": "system_cost", "by": "sector"}),
        _always,
    ),
    ComparePlot(
        4,
        "c04-emissions-by-sector",
        "Emissions by sector",
        "How much CO2 each scenario emits and removes, sector by sector.",
        "stacked",
        _fixed({"metric": "emissions", "by": "sector"}),
        _emissions,
    ),
    ComparePlot(
        5,
        "c05-emissions-change-by-source",
        "Change in emissions by source",
        "Which sources make each scenario's emissions differ from the reference.",
        "delta",
        _fixed({"metric": "emissions", "by": "carrier"}),
        _emissions,
    ),
    ComparePlot(
        6,
        "c06-capacity-expansion-by-sector",
        "New capacity by sector",
        "What each scenario builds on top of the existing fleet, sector by sector.",
        "stacked",
        _fixed(
            {
                "metric": "expanded_capacity",
                "by": "carrier",
                "panels": "sector",
                "components": ["Generator", "Link", "StorageUnit"],
                "fold": 6,
            }
        ),
        _always,
    ),
    ComparePlot(
        7,
        "c07-power-capacity-mix",
        "Power capacity mix",
        "The generation and storage capacity each scenario ends up with.",
        "stacked",
        _power_capacity,
        _electricity,
    ),
    ComparePlot(
        8,
        "c08-storage-capacity",
        "Storage energy capacity",
        "How much energy each scenario can store, by storage technology.",
        "stacked",
        _fixed(
            {
                "metric": "optimal_capacity",
                "by": "carrier",
                "storage": True,
                "components": ["StorageUnit", "Store"],
            }
        ),
        _storage,
    ),
    ComparePlot(
        9,
        "c09-transmission-capacity",
        "Transmission capacity",
        "How much line, link and pipeline capacity each scenario has.",
        "stacked",
        _grid_capacity,
        _grid,
    ),
    ComparePlot(
        10,
        "c10-energy-balance-by-sector",
        "Energy balance by sector",
        "What supplies and draws each sector's energy, scenario by scenario.",
        "stacked",
        _fixed(
            {
                "metric": "energy_balance",
                "by": "carrier",
                "panels": "sector",
                "fold": 6,
            }
        ),
        _sectors,
    ),
    ComparePlot(
        11,
        "c11-electricity-generation-mix",
        "Electricity generation mix",
        "Each scenario's electricity supply, as shares by technology.",
        "stacked",
        _generation_mix,
        _electricity,
    ),
    ComparePlot(
        12,
        "c12-curtailment",
        "Curtailment",
        "How much available wind, solar and hydro each scenario throws away.",
        "stacked",
        # a link's availability (an EV charger's) is no resource thrown away
        _fixed({"metric": "curtailment", "by": "carrier", "components": ["Generator"]}),
        _generators,
    ),
    ComparePlot(
        13,
        "c13-mean-prices",
        "Mean prices",
        "The load-weighted mean price of each energy carrier, by scenario.",
        "dots",
        _mean_prices,
        _loads,
    ),
    ComparePlot(
        14,
        "c14-price-duration-curves",
        "Electricity price duration curves",
        "How often electricity is cheap or expensive in each scenario.",
        "lines",
        _price_curves,
        _timed,
    ),
    ComparePlot(
        15,
        "c15-capacity-factors",
        "Capacity factors",
        "How hard each scenario runs its generators.",
        "dots",
        _fixed(
            {"metric": "capacity_factor", "by": "carrier", "components": ["Generator"]}
        ),
        _generators,
    ),
    ComparePlot(
        16,
        "c16-market-values",
        "Market values",
        "What a MWh from each technology earns on the electricity market.",
        "dots",
        _market_values,
        _electricity,
    ),
    ComparePlot(
        17,
        "c17-scorecard",
        "Scenario scorecard",
        "The headline numbers of every scenario, shaded by how they compare.",
        "scorecard",
        _fixed({}),
        _always,
    ),
    ComparePlot(
        18,
        "c18-investment-by-technology",
        "New investment by technology",
        "What each scenario spends on new capacity a year, by technology.",
        "stacked",
        _fixed({"metric": "expanded_capex", "by": "carrier"}),
        _always,
    ),
    ComparePlot(
        19,
        "c19-monthly-electricity-prices",
        "Electricity prices by month",
        "How the electricity price moves through the year in each scenario.",
        "lines",
        _monthly_prices,
        _timed,
    ),
    ComparePlot(
        20,
        "c20-heat-supply-mix",
        "Heat supply mix",
        "Which technologies supply each scenario's heat, as shares.",
        "stacked",
        _heat_mix,
        _heat,
    ),
    ComparePlot(
        21,
        "c21-hydrogen-balance",
        "Hydrogen balance",
        "How each scenario makes its hydrogen and what uses it.",
        "stacked",
        _hydrogen_balance,
        _hydrogen,
    ),
)

PLOTS_BY_SLUG: Final = {p.slug: p for p in COMPARE_PLOTS}
