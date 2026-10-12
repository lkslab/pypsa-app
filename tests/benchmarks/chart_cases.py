"""One param set per chart recipe form, shared by the render benchmarks.

Every set must stay under `MAX_ROWS` on the 8760-snapshot scale record, so the
time-axis cases bucket by day, and the duration curve follows one carrier.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class BenchCase(NamedTuple):
    """One chart to time: its case name, recipe and params."""

    name: str
    recipe: str
    params: dict[str, Any]


_CAPACITY: dict[str, Any] = {"metric": "optimal_capacity", "groupby": ["carrier"]}
_BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    # The scale record has 30 balance carriers, over the 24 series a chart draws.
    "filters": {
        "bus_carrier": "AC",
        "carrier": ["onwind", "offwind-ac", "solar", "CCGT"],
    },
    "step": "D",
}

BENCH_CASES: tuple[BenchCase, ...] = (
    BenchCase("statistics_bar", "statistics", {**_CAPACITY, "kind": "bar"}),
    BenchCase(
        "statistics_stacked_bar",
        "statistics",
        {
            "metric": "optimal_capacity",
            # Stacks 3 series on the scale record; the small one only has AC.
            "groupby": ["carrier", "bus_carrier"],
            "filters": {"bus_carrier": ["AC", "low voltage", "H2"]},
            "kind": "stacked_bar",
        },
    ),
    BenchCase("statistics_line", "statistics", {**_BALANCE, "kind": "line"}),
    BenchCase("statistics_area", "statistics", {**_BALANCE, "kind": "area"}),
    BenchCase(
        "duration_curve",
        "duration_curve",
        {
            "metric": "energy_balance",
            "groupby": ["bus_carrier"],
            "filters": {"carrier": "wind"},
            "groupby_time": "none",
        },
    ),
    BenchCase("heatmap", "heatmap", {**_BALANCE}),
    BenchCase(
        "attribute_members",
        "attribute",
        {"component": "Link", "attribute": "p_nom"},
    ),
    BenchCase(
        "attribute_time",
        "attribute",
        {
            "component": "Link",
            "attribute": "p0",
            "over": "time",
            "chart": "line",
            "step": "D",
        },
    ),
    BenchCase("sankey", "sankey", {}),
    BenchCase("cost_treemap", "cost_treemap", {}),
    BenchCase("capacity_map", "capacity_map", {}),
    BenchCase("conversion_graph", "conversion_graph", {}),
)
