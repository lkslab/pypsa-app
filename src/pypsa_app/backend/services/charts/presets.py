"""Named chart presets the assistant's knowledge topics cite by id."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.schemas.charts import Source


@dataclass(frozen=True)
class Preset:
    id: str
    purpose: str
    source: Source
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
)

PRESETS: dict[str, Preset] = {p.id: p for p in _PRESETS}


def presets_prose() -> str:
    """One `- <id>: <purpose>. <line>` line per preset."""
    return "\n".join(f"- {p.id}: {p.purpose}. {p.line()}" for p in PRESETS.values())
