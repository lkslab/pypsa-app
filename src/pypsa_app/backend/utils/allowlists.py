"""What the API accepts for statistics and visualisations.

Literals rather than frozensets, so pydantic validates them, OpenAPI publishes
them and the generated TypeScript gets the unions — one definition instead of a
hand validator here and a copied constant in the frontend.
"""

from typing import Literal

StatisticName = Literal[
    "capacity_factor",
    "capex",
    "curtailment",
    "energy_balance",
    "expanded_capacity",
    "expanded_capex",
    "fom",
    "installed_capacity",
    "installed_capex",
    "market_value",
    "opex",
    "optimal_capacity",
    "overnight_cost",
    "prices",
    "revenue",
    "supply",
    "system_cost",
    "transmission",
    "withdrawal",
]

VizType = Literal[
    "area",
    "bar",
    "box",
    "histogram",
    "line",
    "map",
    "scatter",
    "violin",
]
