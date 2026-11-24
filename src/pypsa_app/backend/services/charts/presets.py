"""Named chart presets the assistant's knowledge topics cite by id."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Preset:
    id: str
    purpose: str
    source: str
    form: str
    query: Mapping[str, Any]

    def line(self) -> str:
        """`source=<source> form=<form> query=<compact JSON>`."""
        query = json.dumps(dict(self.query), separators=(",", ":"))
        return f"source={self.source} form={self.form} query={query}"


_PRESETS = (
    Preset(
        "capacity_mix",
        "what the system built: capacity by carrier, one bar per network",
        "statistics",
        "stacked_bar",
        {"metric": "optimal_capacity", "groupby": ["carrier"]},
    ),
    Preset(
        "compare_system_cost",
        "what each scenario costs: system cost by carrier, one bar per network",
        "statistics",
        "bar",
        {"metric": "system_cost", "groupby": ["carrier"]},
    ),
    Preset(
        "dispatch_weeks",
        "the hourly balance of one bus carrier; add a window for the weeks that "
        "bind, change bus_carrier for heat or hydrogen",
        "statistics",
        "area",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "none",
        },
    ),
    Preset(
        "marginal_prices",
        "the level: load-weighted mean price per bus carrier, one bar per network",
        "statistics",
        "bar",
        {"metric": "prices", "groupby": ["bus_carrier"]},
    ),
    Preset(
        "price_duration",
        "the statistics: each bus carrier's price sorted descending over the "
        "share of snapshots",
        "statistics",
        "duration_curve",
        {"metric": "prices", "groupby": ["bus_carrier"], "step": "snapshot"},
    ),
    Preset(
        "price_heatmap",
        "the temporal shape: daily price per bus carrier, time on x",
        "statistics",
        "heatmap",
        {"metric": "prices", "groupby": ["bus_carrier"], "step": "D"},
    ),
    Preset(
        "compare_cost_by_sector",
        "what each scenario costs, split by sector",
        "compare",
        "stacked",
        {"metric": "system_cost", "by": "sector"},
    ),
    Preset(
        "compare_emissions_change",
        "how each scenario's emissions differ from the reference, by carrier",
        "compare",
        "delta",
        {"metric": "emissions", "by": "carrier"},
    ),
    Preset(
        "compare_capacity_expansion",
        "the capacity each scenario adds, by sector",
        "compare",
        "stacked",
        {"metric": "expanded_capacity", "by": "sector"},
    ),
    Preset(
        "compare_transmission",
        "the AC lines and links each scenario builds, by carrier",
        "compare",
        "stacked",
        {
            "metric": "optimal_capacity",
            "by": "carrier",
            "components": ["Line", "Link"],
            "bus_carrier": "AC",
        },
    ),
    Preset(
        "compare_energy_balance",
        "supply and demand per scenario on every bus, by sector",
        "compare",
        "stacked",
        {"metric": "energy_balance", "by": "sector", "direction": "both"},
    ),
    Preset(
        "compare_curtailment",
        "the energy each scenario curtails, by carrier",
        "compare",
        "stacked",
        {"metric": "curtailment", "by": "carrier"},
    ),
    Preset(
        "compare_price_duration",
        "each scenario's AC price sorted over the share of snapshots",
        "compare",
        "lines",
        {"metric": "prices", "bus_carrier": "AC", "curve": "duration"},
    ),
    Preset(
        "compare_capacity_factors",
        "how hard each scenario runs its generators, by carrier",
        "compare",
        "dots",
        {"metric": "capacity_factor", "by": "carrier", "components": ["Generator"]},
    ),
    Preset(
        "compare_market_values",
        "what each carrier earns per MWh in each scenario on AC",
        "compare",
        "dots",
        {"metric": "market_value", "by": "carrier", "bus_carrier": "AC"},
    ),
    Preset(
        "compare_investment",
        "each scenario's capital cost, by carrier",
        "compare",
        "stacked",
        {"metric": "capex", "by": "carrier"},
    ),
    Preset(
        "compare_monthly_prices",
        "each scenario's AC price by month",
        "compare",
        "lines",
        {"metric": "prices", "bus_carrier": "AC", "curve": "monthly"},
    ),
    Preset(
        "compare_heat_supply",
        "what supplies heat in each scenario, by carrier",
        "compare",
        "stacked",
        {"metric": "supply", "by": "carrier", "sector": ["Heat"]},
    ),
    Preset(
        "compare_hydrogen_balance",
        "hydrogen supply and demand per scenario, by carrier",
        "compare",
        "stacked",
        {
            "metric": "energy_balance",
            "by": "carrier",
            "bus_carrier": "H2",
            "direction": "both",
        },
    ),
)

PRESETS: dict[str, Preset] = {p.id: p for p in _PRESETS}


def presets_prose() -> str:
    """One `- <id>: <purpose>. <line>` line per preset."""
    return "\n".join(f"- {p.id}: {p.purpose}. {p.line()}" for p in PRESETS.values())
