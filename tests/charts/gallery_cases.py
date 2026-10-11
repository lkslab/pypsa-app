"""Named gallery cases: one chart each, `(recipe, parity fixture, params)`.

The gallery renders every case against the statistics parity fixtures so a
human can look at what each recipe and each `kind` actually draws.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class GalleryCase(NamedTuple):
    """One chart to draw: its recipe, the fixture it runs on and its params."""

    name: str
    recipe: str
    fixture: str
    params: dict[str, Any]


_CAPACITY = {"metric": "installed_capacity", "groupby": ["carrier"]}
_BALANCE = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
}

# The views want the time axis kept, which `groupby_time: none` does.
_NO_TIME = {**_BALANCE, "groupby_time": "none"}

GALLERY_CASES: tuple[GalleryCase, ...] = (
    # the generic recipe, every kind
    GalleryCase(
        "statistics-bar", "statistics", "ac_dc_meshed", {**_CAPACITY, "kind": "bar"}
    ),
    GalleryCase(
        "statistics-stacked-bar",
        "statistics",
        "storage_hvdc",
        {
            "metric": "optimal_capacity",
            "groupby": ["bus_carrier", "carrier"],
            "kind": "stacked_bar",
        },
    ),
    GalleryCase(
        "statistics-line",
        "statistics",
        "ac_dc_meshed",
        {**_BALANCE, "kind": "line"},
    ),
    GalleryCase(
        "statistics-area",
        "statistics",
        "ac_dc_meshed",
        {**_BALANCE, "kind": "area"},
    ),
    # multi-network comparison
    GalleryCase(
        "statistics-multi-network-bar",
        "statistics",
        "comparison",
        {**_CAPACITY, "kind": "bar"},
    ),
    # the two views
    GalleryCase("duration-curve", "duration_curve", "ac_dc_meshed", dict(_NO_TIME)),
    GalleryCase(
        "duration-curve-multi-network",
        "duration_curve",
        "comparison",
        # a whole balance sums to zero per network, so follow one carrier instead
        {
            "metric": "energy_balance",
            "groupby": ["bus_carrier"],
            "filters": {"carrier": "wind"},
            "groupby_time": "none",
        },
    ),
    GalleryCase("heatmap", "heatmap", "ac_dc_meshed", {**_BALANCE, "step": "D"}),
    # the handcrafted recipes
    GalleryCase(
        "attribute-bar",
        "attribute",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p_nom"},
    ),
    GalleryCase(
        "attribute-line",
        "attribute",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p0", "over": "time", "chart": "line"},
    ),
    GalleryCase("sankey", "sankey", "storage_hvdc", {}),
    GalleryCase("cost-treemap", "cost_treemap", "storage_hvdc", {}),
    GalleryCase("capacity-map", "capacity_map", "ac_dc_meshed", {}),
    GalleryCase("capacity-map-scigrid", "capacity_map", "scigrid_de", {}),
    GalleryCase("conversion-graph", "conversion_graph", "model_energy", {}),
)
