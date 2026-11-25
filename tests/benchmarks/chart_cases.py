"""One query per chart source and form, shared by the render benchmarks.

Every set stays under `MAX_ROWS` on the scale record, so time axes bucket by day.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class BenchCase(NamedTuple):
    """One chart to time: its case name, source, form, query and facet."""

    name: str
    source: str
    form: str
    query: dict[str, Any]
    facet: str | None = None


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
    BenchCase("statistics_bar", "statistics", "bar", _CAPACITY),
    BenchCase(
        "statistics_stacked_bar",
        "statistics",
        "stacked_bar",
        {
            "metric": "optimal_capacity",
            # Stacks 3 series on the scale record; the small one only has AC.
            "groupby": ["carrier", "bus_carrier"],
            "filters": {"bus_carrier": ["AC", "low voltage", "H2"]},
        },
    ),
    BenchCase("statistics_line", "statistics", "line", _BALANCE),
    BenchCase("statistics_area", "statistics", "area", _BALANCE),
    BenchCase(
        "duration_curve",
        "statistics",
        "duration_curve",
        {
            "metric": "energy_balance",
            "groupby": ["bus_carrier"],
            "filters": {"carrier": "wind"},
            "groupby_time": "none",
        },
    ),
    BenchCase("heatmap", "statistics", "heatmap", _BALANCE),
    BenchCase(
        "attribute_members",
        "attribute",
        "bar",
        {"component": "Link", "attribute": "p_nom"},
    ),
    BenchCase(
        "attribute_time",
        "attribute",
        "line",
        {"component": "Link", "attribute": "p0", "step": "D"},
    ),
    BenchCase("sankey", "sankey", "sankey", {}),
    BenchCase("cost_treemap", "cost_treemap", "cost_treemap", {}),
    BenchCase("capacity_map", "capacity_map", "capacity_map", {}),
    BenchCase("conversion_graph", "conversion_graph", "conversion_graph", {}),
    BenchCase("dispatch_storage", "dispatch", "storage", {}),
    BenchCase("dispatch_generator", "dispatch", "generator", {}),
)
