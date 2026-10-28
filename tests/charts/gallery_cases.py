"""Named gallery cases: one chart each, `(source, form, parity fixture, query)`.

The gallery renders every case against the statistics parity fixtures so a
human can look at what each source and each form actually draws. The sweep
cases (`SWEEP_CASES`) name no fixture: each is drawn over every record of the
chart corpus (`tests/corpus/manifest.yaml`) into one contact sheet per case.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class GalleryCase(NamedTuple):
    """One chart to draw: its source and form, the fixture it runs on and its query."""

    name: str
    source: str
    form: str
    fixture: str
    query: dict[str, Any]
    facet: str | None = None


_CAPACITY = {"metric": "installed_capacity", "groupby": ["carrier"]}
_BALANCE = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
}

# The views want the time axis kept, which `groupby_time: none` does.
_NO_TIME = {**_BALANCE, "groupby_time": "none"}

GALLERY_CASES: tuple[GalleryCase, ...] = (
    # the statistics source, every generic form
    GalleryCase("statistics-bar", "statistics", "bar", "ac_dc_meshed", dict(_CAPACITY)),
    GalleryCase(
        "statistics-stacked-bar",
        "statistics",
        "stacked_bar",
        "storage_hvdc",
        {"metric": "optimal_capacity", "groupby": ["bus_carrier", "carrier"]},
    ),
    GalleryCase(
        "statistics-stacked-bar-facet",
        "statistics",
        "stacked_bar",
        "storage_hvdc",
        {"metric": "energy_balance", "groupby": ["carrier", "bus_carrier"]},
        "bus_carrier",
    ),
    GalleryCase(
        "statistics-line", "statistics", "line", "ac_dc_meshed", dict(_BALANCE)
    ),
    GalleryCase(
        "statistics-area", "statistics", "area", "ac_dc_meshed", dict(_BALANCE)
    ),
    # multi-network comparison
    GalleryCase(
        "statistics-multi-network-bar",
        "statistics",
        "bar",
        "comparison",
        dict(_CAPACITY),
    ),
    # the two time forms
    GalleryCase(
        "duration-curve",
        "statistics",
        "duration_curve",
        "ac_dc_meshed",
        dict(_NO_TIME),
    ),
    GalleryCase(
        "duration-curve-multi-network",
        "statistics",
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
    GalleryCase(
        "heatmap",
        "statistics",
        "heatmap",
        "ac_dc_meshed",
        {**_BALANCE, "step": "D"},
    ),
    # the attribute source, every form
    GalleryCase(
        "attribute-bar",
        "attribute",
        "bar",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p_nom"},
    ),
    GalleryCase(
        "attribute-line",
        "attribute",
        "line",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p0"},
    ),
    GalleryCase(
        "attribute-heatmap",
        "attribute",
        "heatmap",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p0", "step": "D"},
    ),
    # the specials
    GalleryCase("sankey", "sankey", "sankey", "storage_hvdc", {}),
    GalleryCase("cost-treemap", "cost_treemap", "cost_treemap", "storage_hvdc", {}),
    # reads the synthetic dataset store's technology-data tables too
    GalleryCase(
        "technology-costs",
        "technology_costs",
        "bar",
        "carbon_management",
        {"family": "hydrogen_supply"},
    ),
    GalleryCase("capacity-map", "capacity_map", "capacity_map", "ac_dc_meshed", {}),
    GalleryCase(
        "capacity-map-scigrid", "capacity_map", "capacity_map", "scigrid_de", {}
    ),
    GalleryCase("price-map", "price_map", "price_map", "ac_dc_meshed", {}),
    GalleryCase(
        "conversion-graph", "conversion_graph", "conversion_graph", "model_energy", {}
    ),
    GalleryCase(
        "conversion-sankey",
        "conversion_sankey",
        "conversion_sankey",
        "model_energy",
        {},
    ),
    GalleryCase("emissions", "emissions", "emissions", "ac_dc_meshed", {}),
)


_DISPATCH_CASES: tuple[GalleryCase, ...] = (
    GalleryCase("dispatch-storage", "dispatch", "storage", "model_energy", {}),
    GalleryCase("dispatch-generator", "dispatch", "generator", "ac_dc_meshed", {}),
)
# The compare source over the ten-price scenario set, every form.
_COMPARE_CASES: tuple[GalleryCase, ...] = (
    GalleryCase(
        "compare-stacked",
        "compare",
        "stacked",
        "scenarios",
        {"metric": "system_cost", "by": "sector"},
    ),
    GalleryCase(
        "compare-delta",
        "compare",
        "delta",
        "scenarios",
        {"metric": "emissions", "by": "carrier"},
    ),
    GalleryCase(
        "compare-dots",
        "compare",
        "dots",
        "scenarios",
        {"metric": "prices", "by": "bus_carrier"},
    ),
    GalleryCase(
        "compare-lines",
        "compare",
        "lines",
        "scenarios",
        {"metric": "prices", "by": "none", "bus_carrier": "AC"},
    ),
    GalleryCase("compare-scorecard", "compare", "scorecard", "scenarios", {}),
)

GALLERY_CASES = (*GALLERY_CASES, *_DISPATCH_CASES, *_COMPARE_CASES)


class InputCase(NamedTuple):
    """One input chart to draw: its source and form, and the query over the
    input fixture (`tests/fixtures/inputs/demo`, a Schleswig-Holstein slice).
    A map draws its context from the synthetic tile store unless `bare`."""

    name: str
    source: str
    form: str
    query: dict[str, Any]
    bare: bool = False


_SH = {"bbox": [7.5, 53.2, 11.6, 55.3]}
# wide enough for the continent zoom (over 15 degrees)
_WIDE = {"bbox": [-2.0, 47.0, 18.0, 58.0]}

INPUT_CASES: tuple[InputCase, ...] = (
    InputCase(
        "resource-map-co2-model",
        "resource_map",
        "map",
        {"layer": "co2_storage", "run": "demo"},
    ),
    InputCase(
        "resource-map-co2-window",
        "resource_map",
        "map",
        {"layer": "co2_storage", "run": "demo", "window": _SH, "regions": True},
    ),
    InputCase(
        "resource-map-co2-bare",
        "resource_map",
        "map",
        {"layer": "co2_storage", "run": "demo", "window": _SH},
        bare=True,
    ),
    InputCase(
        "resource-map-salt-caverns",
        "resource_map",
        "map",
        {"layer": "salt_caverns", "run": "demo", "window": _SH, "regions": True},
    ),
    # the weather-cell, plant and grid layers at region scale (the SH window)
    # and at continent scale (a wide window around it)
    InputCase(
        "resource-map-cf-region",
        "resource_map",
        "map",
        {"layer": "capacity_factor", "run": "demo", "window": _SH},
    ),
    InputCase(
        "resource-map-cf-continent",
        "resource_map",
        "map",
        {"layer": "capacity_factor", "run": "demo", "tech": "solar", "window": _WIDE},
    ),
    # the model regions filled by their capacity factor and potential
    InputCase(
        "resource-map-cf-regions-region",
        "resource_map",
        "map",
        {"layer": "capacity_factor", "by": "region", "run": "demo", "window": _SH},
    ),
    InputCase(
        "resource-map-cf-regions-continent",
        "resource_map",
        "map",
        {"layer": "capacity_factor", "by": "region", "run": "demo", "window": _WIDE},
    ),
    InputCase(
        "resource-map-potential-offshore",
        "resource_map",
        "map",
        {"layer": "potential", "tech": "offwind", "run": "demo", "window": _SH},
    ),
    InputCase(
        "resource-map-land-region",
        "resource_map",
        "map",
        {"layer": "land_availability", "run": "demo", "window": _SH},
    ),
    InputCase(
        "resource-map-land-continent",
        "resource_map",
        "map",
        {"layer": "land_availability", "run": "demo", "window": _WIDE},
    ),
    InputCase(
        "resource-map-plants-region",
        "resource_map",
        "map",
        {"layer": "power_plants", "run": "demo", "window": _SH},
    ),
    InputCase(
        "resource-map-plants-continent",
        "resource_map",
        "map",
        {"layer": "power_plants", "run": "demo", "window": _WIDE},
    ),
    InputCase(
        "resource-map-grid-region",
        "resource_map",
        "map",
        {"layer": "grid", "run": "demo", "window": _SH, "regions": True},
    ),
    InputCase(
        "resource-map-grid-continent",
        "resource_map",
        "map",
        {"layer": "grid", "run": "demo", "window": _WIDE},
    ),
    InputCase(
        "resource-map-plants-on-grid",
        "resource_map",
        "map",
        {"layer": "plants_on_grid", "run": "demo", "window": _SH},
    ),
)

# The layers that need no run, over the synthetic dataset store
# (`tests/helpers/storedata.py`): at region scale (one country, or the SH
# window for the land cover) and at continent scale.
_DE = {"countries": ["DE"]}
STORE_CASES: tuple[InputCase, ...] = (
    InputCase(
        "store-built-up-region",
        "resource_map",
        "map",
        {"layer": "built_up", "window": _SH},
    ),
    InputCase(
        "store-built-up-continent",
        "resource_map",
        "map",
        {"layer": "built_up", "window": _WIDE},
    ),
    InputCase(
        "store-cf-cells-region",
        "resource_map",
        "map",
        {"layer": "cell_capacity_factor", "tech": "onwind", "window": _SH},
    ),
    InputCase(
        "store-cf-cells-continent",
        "resource_map",
        "map",
        {"layer": "cell_capacity_factor", "tech": "solar", "window": _DE},
    ),
    InputCase(
        "store-plants-region",
        "resource_map",
        "map",
        {"layer": "existing_plants", "window": _SH},
    ),
    InputCase(
        "store-plants-continent",
        "resource_map",
        "map",
        {"layer": "existing_plants", "window": _WIDE},
    ),
    InputCase(
        "store-plant-fleet-countries",
        "plant_fleet",
        "bar",
        {"window": _DE},
        bare=True,
    ),
    InputCase("store-plant-fleet-europe", "plant_fleet", "bar", {}, bare=True),
    InputCase(
        "store-grid-region",
        "resource_map",
        "map",
        {"layer": "existing_grid", "window": _SH},
    ),
    InputCase(
        "store-grid-countries",
        "resource_map",
        "map",
        {"layer": "existing_grid", "window": _DE},
    ),
    InputCase(
        "store-population-countries",
        "resource_map",
        "map",
        {"layer": "population", "window": {"countries": ["DE", "DK"]}},
    ),
    InputCase(
        "store-population-europe", "resource_map", "map", {"layer": "population"}
    ),
    InputCase(
        "store-land-cover-onwind-region",
        "resource_map",
        "map",
        {"layer": "land_cover", "tech": "onwind", "window": _SH},
    ),
    InputCase(
        "store-land-cover-solar-countries",
        "resource_map",
        "map",
        {"layer": "land_cover", "tech": "solar", "window": _DE},
    ),
    InputCase(
        "store-industry-sites-europe",
        "resource_map",
        "map",
        {"layer": "industry_sites"},
    ),
    InputCase(
        "store-industry-sites-countries",
        "resource_map",
        "map",
        {"layer": "industry_sites", "window": _DE},
    ),
    InputCase(
        "store-dh-areas-countries",
        "resource_map",
        "map",
        {"layer": "dh_areas", "window": {"countries": ["DE", "DK"]}},
    ),
    InputCase("store-dh-areas-europe", "resource_map", "map", {"layer": "dh_areas"}),
    InputCase(
        "store-geothermal-countries",
        "resource_map",
        "map",
        {"layer": "geothermal_temperature", "window": _DE},
    ),
    InputCase(
        "store-geothermal-5km-region",
        "resource_map",
        "map",
        {"layer": "geothermal_temperature", "depth_km": 5, "window": _SH},
    ),
    InputCase(
        "store-emission-history-countries",
        "emission_history",
        "area",
        {"window": {"countries": ["DE", "FR"]}},
        bare=True,
    ),
    InputCase(
        "store-emission-history-co2",
        "emission_history",
        "area",
        {"gas": "co2"},
        bare=True,
    ),
    InputCase(
        "store-energy-balance-sectors",
        "energy_balance",
        "bar",
        {"window": _DE},
        bare=True,
    ),
    InputCase(
        "store-energy-balance-countries",
        "energy_balance",
        "bar",
        {"window": {"countries": ["DE", "FR"]}, "by": "country"},
        bare=True,
    ),
    InputCase(
        "store-industry-heat-bands",
        "industry_heat",
        "bar",
        {"window": _DE},
        bare=True,
    ),
    InputCase(
        "store-industry-heat-countries",
        "industry_heat",
        "bar",
        {"window": {"countries": ["DE", "FR"]}, "by": "country"},
        bare=True,
    ),
    InputCase(
        "store-technology-assumptions-steam",
        "technology_assumptions",
        "bar",
        {"family": "industry_steam"},
        bare=True,
    ),
)


class SweepCase(NamedTuple):
    """One chart to draw over every corpus record: source, form and a query
    that names nothing record-specific."""

    name: str
    source: str
    form: str
    query: dict[str, Any]
    facet: str | None = None


# Single-network, record-agnostic: every query validates against the source's
# `query_model` without naming a carrier or component the record may lack.
SWEEP_CASES: tuple[SweepCase, ...] = (
    SweepCase("sankey", "sankey", "sankey", {}),
    SweepCase("cost-treemap", "cost_treemap", "cost_treemap", {}),
    SweepCase("technology-costs", "technology_costs", "bar", {}),
    SweepCase("capacity-map", "capacity_map", "capacity_map", {}),
    SweepCase("price-map", "price_map", "price_map", {}),
    SweepCase("conversion-graph", "conversion_graph", "conversion_graph", {}),
    SweepCase("conversion-sankey", "conversion_sankey", "conversion_sankey", {}),
    SweepCase("emissions", "emissions", "emissions", {}),
    SweepCase("statistics-bar", "statistics", "bar", dict(_CAPACITY)),
    SweepCase("statistics-area", "statistics", "area", dict(_NO_TIME)),
    SweepCase(
        "statistics-duration-curve", "statistics", "duration_curve", dict(_NO_TIME)
    ),
    SweepCase("statistics-heatmap", "statistics", "heatmap", {**_BALANCE, "step": "D"}),
)
