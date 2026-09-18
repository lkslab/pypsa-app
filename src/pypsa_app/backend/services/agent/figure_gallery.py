"""The figure gallery: every chart the app can draw, under production inputs.

One row per chart the assistant produces (the app-drawn `fig-assumptions`,
the results analyst's four anchors and its `fig-extra` shapes) plus one row
for the failure surfaces, each row holding a few variants of the same chart
with the inputs a real study hands it: many categories, long technology
names, missing values, extra horizons, a sankey cycle, a year of hourly
snapshots. The Figures workspace tab renders them through the same client
path a chat figure takes, so what the gallery shows is what a session shows.

Pure and deterministic: the specs are built once per process and cached.
The standard charts go through the figure templates the analyst's
`draw_figure` tool and the assumptions service use, never a copy of their
layout; an input a template refuses is shown as the refusal text the analyst
would have read. Every variant except the flagged failure one passes
`validate_figure`, the check every model-authored figure passes.
"""

from __future__ import annotations

import functools
import json
import random
from typing import Any

import pandas as pd

from pypsa_app.backend.services.agent import figure_templates as templates
from pypsa_app.backend.services.agent.assumptions_figure import (
    FIGURE_NAME as ASSUMPTIONS_NAME,
)
from pypsa_app.backend.services.agent.assumptions_figure import (
    build_assumptions_figure,
    prepare_costs_table,
)
from pypsa_app.backend.services.agent.assumptions_plan import (
    default_plan,
    template_args,
)
from pypsa_app.backend.services.agent.figure_spec import validate_figure
from pypsa_app.backend.services.agent.figure_templates import FigureTemplateError
from pypsa_app.backend.services.agent.figures import FIGURE_JSON_MAX_BYTES

_SEED = 20260915

# The carriers a pypsa-eur electricity study reports, in the names the
# client's carrier colour registry knows.
_CARRIERS = (
    "onwind",
    "offwind-ac",
    "offwind-dc",
    "solar",
    "solar-hsat",
    "ror",
    "hydro",
    "PHS",
    "nuclear",
    "CCGT",
    "OCGT",
    "coal",
    "lignite",
    "biomass",
    "battery",
    "H2",
)

_COUNTRIES = (
    "AT", "BE", "BG", "CH", "CZ", "DE", "DK", "EE", "ES", "FI",
    "FR", "GB", "GR", "HR", "HU", "IE", "IT", "LT", "LU", "LV",
    "NL", "NO", "PL", "PT", "RO", "SE", "SI", "SK", "XK", "BA",
)  # fmt: skip


# ── building blocks ───────────────────────────────────────────────────────


def _dataset(columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    return {"columns": columns, "rows": rows}


def _spec(option: dict[str, Any], datasets: dict[str, Any]) -> dict[str, Any]:
    return {"version": 1, "option": option, "datasets": datasets}


def _variant(
    label: str, quirk: str, spec: dict[str, Any], *, validated: bool = True
) -> dict[str, Any]:
    if validated:
        validate_figure(json.dumps(spec).encode(), max_bytes=FIGURE_JSON_MAX_BYTES)
    return {
        "label": label,
        "quirk": quirk,
        "validated": validated,
        "spec": spec,
        "error": None,
    }


def _drawn(label: str, quirk: str, kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """A variant drawn by a template; a refusal becomes the variant's error."""
    try:
        spec = templates.draw(kind, data)
    except FigureTemplateError as exc:
        return {
            "label": label,
            "quirk": quirk,
            "validated": True,
            "spec": None,
            "error": exc.detail,
        }
    return _variant(label, quirk, spec)


def _row(name: str, description: str, variants: list[dict[str, Any]]) -> dict[str, Any]:
    return {"name": name, "description": description, "variants": variants}


def _centroids() -> dict[str, tuple[float, float]]:
    """A point inside each bundled country: the mean of its largest ring."""
    out: dict[str, tuple[float, float]] = {}
    for feature in templates.basemap()["features"]:
        geometry = feature["geometry"]
        polygons = (
            [geometry["coordinates"]]
            if geometry["type"] == "Polygon"
            else geometry["coordinates"]
        )
        ring = max((p[0] for p in polygons), key=len)
        lon = sum(c[0] for c in ring) / len(ring)
        lat = sum(c[1] for c in ring) / len(ring)
        out[feature["properties"]["name"]] = (round(lon, 2), round(lat, 2))
    return out


# ── fig-assumptions: the real builder over a realistic costs table ────────

# Long-format technology-data rows (technology, parameter, value, unit,
# source), the numbers of technology-data v0.15 for 2030 as the app's test
# fixture carries them, extended with the technologies the electricity
# config's default carriers map to.
_RAW_2030: tuple[tuple[str, str, float, str, str], ...] = (
    ("CCGT", "FOM", 3.3494, "%/year", "DEA"),
    ("CCGT", "VOM", 5.6104, "EUR/MWh", "DEA"),
    ("CCGT", "efficiency", 0.58, "per unit", "DEA"),
    ("CCGT", "investment", 1108.7166, "EUR/kW", "DEA technology catalogue"),
    ("CCGT", "lifetime", 25.0, "years", "DEA"),
    ("OCGT", "FOM", 1.7795, "%/year", "DEA"),
    ("OCGT", "VOM", 6.0111, "EUR/MWh", "DEA"),
    ("OCGT", "efficiency", 0.41, "per unit", "DEA"),
    ("OCGT", "investment", 581.3949, "EUR/kW", "DEA technology catalogue"),
    ("OCGT", "lifetime", 25.0, "years", "DEA"),
    ("battery inverter", "FOM", 0.3375, "%/year", "DEA"),
    ("battery inverter", "efficiency", 0.96, "per unit", "DEA"),
    ("battery inverter", "investment", 213.9279, "EUR/kW", "DEA technology catalogue"),
    ("battery inverter", "lifetime", 10.0, "years", "DEA"),
    ("battery storage", "investment", 189.861, "EUR/kWh", "DEA technology catalogue"),
    ("battery storage", "lifetime", 25.0, "years", "DEA"),
    ("gas", "fuel", 28.4158, "EUR/MWh_th", "IEA WEO"),
    ("nuclear", "FOM", 1.27, "%/year", "Lazard"),
    ("nuclear", "VOM", 4.459, "EUR/MWh_e", "Lazard"),
    ("nuclear", "efficiency", 0.326, "p.u.", "Lazard"),
    ("nuclear", "fuel", 7.4536, "EUR/MWh_th", "Lazard"),
    ("nuclear", "investment", 10805.7038, "EUR/kW_e", "Lazard"),
    ("nuclear", "lifetime", 40.0, "years", "Lazard"),
    ("onwind", "FOM", 1.2167, "%/year", "DEA"),
    ("onwind", "VOM", 1.8033, "EUR/MWh", "DEA"),
    ("onwind", "investment", 1383.3059, "EUR/kW", "DEA technology catalogue"),
    ("onwind", "lifetime", 30.0, "years", "DEA"),
    ("offwind", "FOM", 2.2, "%/year", "DEA"),
    ("offwind", "VOM", 2.7, "EUR/MWh", "DEA"),
    ("offwind", "investment", 1966.0, "EUR/kW", "DEA technology catalogue"),
    ("offwind", "lifetime", 30.0, "years", "DEA"),
    ("solar", "FOM", 1.9495, "%/year", "DEA"),
    ("solar", "VOM", 0.0134, "EUR/MWhel", "DEA"),
    ("solar", "investment", 683.1462, "EUR/kW_e", "DEA technology catalogue"),
    ("solar", "lifetime", 40.0, "years", "DEA"),
    ("solar-utility", "FOM", 2.4757, "%/year", "DEA"),
    ("solar-utility", "investment", 482.4785, "EUR/kW_e", "DEA technology catalogue"),
    ("solar-utility", "lifetime", 40.0, "years", "DEA"),
    ("solar-utility single-axis tracking", "FOM", 2.6, "%/year", "DEA"),
    ("solar-utility single-axis tracking", "investment", 540.0, "EUR/kW_e", "DEA"),
    ("solar-utility single-axis tracking", "lifetime", 40.0, "years", "DEA"),
    ("electrolysis", "FOM", 4.0, "%/year", "DEA"),
    ("electrolysis", "efficiency", 0.67, "per unit", "DEA"),
    ("electrolysis", "investment", 1276.0, "EUR/kW_e", "DEA"),
    ("electrolysis", "lifetime", 25.0, "years", "DEA"),
    ("fuel cell", "FOM", 5.0, "%/year", "DEA"),
    ("fuel cell", "efficiency", 0.5, "per unit", "DEA"),
    ("fuel cell", "investment", 1093.0, "EUR/kW_e", "DEA"),
    ("fuel cell", "lifetime", 10.0, "years", "DEA"),
    ("hydrogen storage underground", "FOM", 0.0, "%/year", "DEA"),
    ("hydrogen storage underground", "investment", 2.0, "EUR/kWh", "DEA"),
    ("hydrogen storage underground", "lifetime", 100.0, "years", "DEA"),
    # Heating: heat pumps carry their coefficient of performance as the
    # efficiency, boilers burn gas.
    ("decentral air-sourced heat pump", "FOM", 2.0, "%/year", "DEA"),
    ("decentral air-sourced heat pump", "efficiency", 3.4, "per unit", "DEA"),
    ("decentral air-sourced heat pump", "investment", 1050.0, "EUR/kW_th", "DEA"),
    ("decentral air-sourced heat pump", "lifetime", 18.0, "years", "DEA"),
    ("central air-sourced heat pump", "FOM", 0.2, "%/year", "DEA"),
    ("central air-sourced heat pump", "efficiency", 3.6, "per unit", "DEA"),
    ("central air-sourced heat pump", "investment", 980.0, "EUR/kW_th", "DEA"),
    ("central air-sourced heat pump", "lifetime", 25.0, "years", "DEA"),
    ("decentral ground-sourced heat pump", "FOM", 2.0, "%/year", "DEA"),
    ("decentral ground-sourced heat pump", "efficiency", 4.0, "per unit", "DEA"),
    ("decentral ground-sourced heat pump", "investment", 1600.0, "EUR/kW_th", "DEA"),
    ("decentral ground-sourced heat pump", "lifetime", 20.0, "years", "DEA"),
    ("decentral resistive heater", "FOM", 2.0, "%/year", "DEA"),
    ("decentral resistive heater", "efficiency", 0.99, "per unit", "DEA"),
    ("decentral resistive heater", "investment", 100.0, "EUR/kW_th", "DEA"),
    ("decentral resistive heater", "lifetime", 20.0, "years", "DEA"),
    ("decentral gas boiler", "FOM", 2.0, "%/year", "DEA"),
    ("decentral gas boiler", "efficiency", 0.95, "per unit", "DEA"),
    ("decentral gas boiler", "fuel", 28.4158, "EUR/MWh_th", "IEA WEO"),
    ("decentral gas boiler", "investment", 300.0, "EUR/kW_th", "DEA"),
    ("decentral gas boiler", "lifetime", 20.0, "years", "DEA"),
    ("central water tank storage", "investment", 0.75, "EUR/kWh", "DEA"),
    ("central water tank storage", "lifetime", 40.0, "years", "DEA"),
    ("decentral water tank storage", "investment", 19.0, "EUR/kWh", "DEA"),
    ("decentral water tank storage", "lifetime", 20.0, "years", "DEA"),
    # Fuels: conversion plants in per-kW of their product, feedstocks as fuel.
    ("Fischer-Tropsch", "FOM", 3.0, "%/year", "DEA"),
    ("Fischer-Tropsch", "efficiency", 0.7, "per unit", "DEA"),
    ("Fischer-Tropsch", "investment", 980.0, "EUR/kW_FT", "DEA"),
    ("Fischer-Tropsch", "lifetime", 25.0, "years", "DEA"),
    ("electrobiofuels", "FOM", 3.0, "%/year", "DEA"),
    ("electrobiofuels", "efficiency", 0.78, "per unit", "DEA"),
    ("electrobiofuels", "investment", 1660.0, "EUR/kW_th", "DEA"),
    ("electrobiofuels", "lifetime", 25.0, "years", "DEA"),
    ("BtL", "FOM", 3.0, "%/year", "DEA"),
    ("BtL", "efficiency", 0.42, "per unit", "DEA"),
    ("BtL", "efficiency-electricity", 0.08, "per unit", "DEA"),
    ("BtL", "investment", 3200.0, "EUR/kW_th", "DEA"),
    ("BtL", "lifetime", 25.0, "years", "DEA"),
    ("methanolisation", "FOM", 3.0, "%/year", "DEA"),
    ("methanolisation", "efficiency", 0.86, "per unit", "DEA"),
    ("methanolisation", "efficiency-heat", 0.1, "per unit", "DEA"),
    ("methanolisation", "investment", 720.0, "EUR/kW_MeOH", "DEA"),
    ("methanolisation", "lifetime", 25.0, "years", "DEA"),
    ("solid biomass", "fuel", 12.0, "EUR/MWh_th", "JRC ENSPRESO"),
    ("biogas", "fuel", 62.0, "EUR/MWh_th", "JRC ENSPRESO"),
)

# Investment learning per horizon, the ratio technology-data carries between
# its yearly files; every other parameter stays.
_LEARNING = {2030: 1.0, 2040: 0.85, 2050: 0.74}

_COSTS_CFG: dict[str, Any] = {
    "year": None,
    "fill_values": {
        "FOM": 0,
        "VOM": 0,
        "efficiency": 1,
        "fuel": 0,
        "investment": 0,
        "lifetime": 25,
        "CO2 intensity": 0,
        "standing losses": 0,
        "discount rate": 0.07,
    },
}


def _raw_costs(
    horizon: int, *, drop: set[tuple[str, str]] | None = None
) -> pd.DataFrame:
    rows = [
        {
            "technology": tech,
            "parameter": parameter,
            "value": value * _LEARNING[horizon] if parameter == "investment" else value,
            "unit": unit,
            "source": source,
        }
        for tech, parameter, value, unit, source in _RAW_2030
        if not drop or (tech, parameter) not in drop
    ]
    return pd.DataFrame(rows)


# Mean capacity factors across a 37-node European model's regions, the
# spread a study's renewables show between the poorest and the best site.
_CAPACITY_FACTORS: dict[str, templates.CapacityFactor] = {
    "onwind": templates.CapacityFactor(
        low_region="IT", low=0.17, high_region="IE", high=0.39, mean=0.27
    ),
    "offwind": templates.CapacityFactor(
        low_region="EE", low=0.33, high_region="IE", high=0.51, mean=0.42
    ),
    "solar": templates.CapacityFactor(
        low_region="FI", low=0.09, high_region="ES", high=0.19, mean=0.13
    ),
    "solar-hsat": templates.CapacityFactor(
        low_region="FI", low=0.11, high_region="ES", high=0.24, mean=0.16
    ),
}


def _sectors(**groups: list[str]) -> dict[str, str]:
    return {tech: name for name, techs in groups.items() for tech in techs}


# The electricity config the sector-coupled variants extend: the default
# plan for a settled sector adds that sector's curated rows to these.
_GALLERY_CFG: dict[str, Any] = {
    "electricity": {
        "renewable_carriers": ["solar", "onwind", "offwind-ac"],
        "conventional_carriers": ["CCGT"],
        "extendable_carriers": {"StorageUnit": ["battery"]},
    }
}


def _planned(tables: dict[int, pd.DataFrame], sectors: list[str]) -> dict[str, Any]:
    """The production path: the default plan for the settled sectors, its
    groups as sector blocks, its kinds and side products as efficiencies."""
    techs, blocks, efficiencies = template_args(
        default_plan(_GALLERY_CFG, tables, sectors=sectors), tables
    )
    return build_assumptions_figure(
        tables,
        techs,
        _CAPACITY_FACTORS,
        efficiencies=efficiencies,
        sectors=blocks,
    )


def _assumptions_row() -> dict[str, Any]:
    five = ["onwind", "offwind", "solar", "CCGT", "battery storage"]
    ten = [
        "solar",
        "onwind",
        "offwind",
        "nuclear",
        "CCGT",
        "battery inverter",
        "battery storage",
        "electrolysis",
        "fuel cell",
        "hydrogen storage underground",
    ]
    tables_one = {2030: prepare_costs_table(_raw_costs(2030), _COSTS_CFG)}
    tables_three = {
        h: prepare_costs_table(_raw_costs(h), _COSTS_CFG) for h in (2030, 2040, 2050)
    }
    # Rows the dataset lacks: pypsa-eur fills efficiency 1, fuel 0, lifetime
    # 25 and investment 0, and the chart must show a gap, not the fill.
    sparse = {
        ("onwind", "lifetime"),
        ("solar", "lifetime"),
        ("solar", "investment"),
        ("CCGT", "efficiency"),
        ("gas", "fuel"),
    }
    tables_sparse = {
        2030: prepare_costs_table(_raw_costs(2030, drop=sparse), _COSTS_CFG)
    }
    return _row(
        ASSUMPTIONS_NAME,
        "The techno-economic sign-off chart the app draws itself from the "
        "workflow's cost data: one panel per quantity the data provides, "
        "technologies down the side, one bar series per planning horizon.",
        [
            _variant(
                "One horizon, five technologies",
                "The intended shape: a storage's energy on the per-kWh panel "
                "and its power (the mean of charger and discharger) on the "
                "per-kW one, capacity factor ranges and round trips on the "
                "efficiency panel.",
                build_assumptions_figure(tables_one, five, _CAPACITY_FACTORS),
            ),
            _variant(
                "Three horizons, the ten default technologies",
                "Bars per horizon in the palette, rows of at most seven "
                "technologies, no value labels.",
                build_assumptions_figure(
                    tables_three, [*ten, "solar-hsat"], _CAPACITY_FACTORS
                ),
            ),
            _variant(
                "Missing rows in the cost data",
                "Rows the dataset lacks draw no bar instead of the fill value, "
                "and a panel no technology has a value for (fuel) goes.",
                build_assumptions_figure(tables_sparse, five, _CAPACITY_FACTORS),
            ),
            _variant(
                "A heating study",
                "The default plan for a study whose tracker settles the "
                "heating sector: power and heat blocks split by a dashed line "
                "in every panel they share; heat pumps' efficiencies are "
                "coefficients of performance.",
                _planned(tables_one, ["heating"]),
            ),
            _variant(
                "An electrobiofuels study",
                "The default plan for the biomass and transport sectors: "
                "three blocks; fuel processes with a side product in the "
                "cost data show it as a hollow point per unit of input.",
                _planned(tables_one, ["biomass", "transport"]),
            ),
        ],
    )


# ── fig-result: grouped bars per carrier, one series per scenario ────────


def _result_data(
    rng: random.Random,
    carriers: list[str],
    scenarios: list[str],
    *,
    unit: str,
    negative: bool = False,
) -> dict[str, Any]:
    base = {carrier: rng.uniform(5, 120) for carrier in carriers}
    series = []
    for scenario in scenarios:
        values = [round(base[c] * rng.uniform(0.6, 1.4), 2) for c in carriers]
        if negative:
            values = [
                -v if c in ("battery", "H2", "PHS") else v
                for c, v in zip(carriers, values, strict=True)
            ]
        series.append({"name": scenario, "data": values})
    return {"categories": carriers, "series": series, "unit": unit}


def _result_row(rng: random.Random) -> dict[str, Any]:
    six = ["onwind", "offwind-ac", "solar", "nuclear", "CCGT", "battery"]
    twelve = list(_CARRIERS[:12])
    return _row(
        "fig-result",
        "The scenario comparison the results analyst leads with: bars per "
        "carrier, one series per scenario in scenario order.",
        [
            _drawn(
                "Two scenarios, six carriers",
                "The intended shape: scenarios take the palette in order, "
                "carriers read their display names.",
                "grouped_bars",
                _result_data(rng, six, ["base", "no_nuclear"], unit="GW"),
            ),
            _drawn(
                "Six scenarios, twelve carriers",
                "Past six categories the bars go horizontal, sorted by the "
                "first scenario, and the card grows to fit them.",
                "grouped_bars",
                _result_data(
                    rng,
                    twelve,
                    ["base", "high_gas", "low_gas", "no_nuclear", "co2_50", "co2_90"],
                    unit="GW",
                ),
            ),
            _drawn(
                "One scenario",
                "One series and no legend: each bar takes its carrier's colour.",
                "grouped_bars",
                _result_data(rng, six, ["base"], unit="GW"),
            ),
            _drawn(
                "Energy with negative values",
                "Storage carriers dip below zero; the axis straddles it and "
                "the bars hang from the zero line.",
                "grouped_bars",
                _result_data(
                    rng,
                    [*six, "H2", "PHS"],
                    ["base", "no_nuclear"],
                    unit="TWh",
                    negative=True,
                ),
            ),
        ],
    )


# ── fig-capacity-map: pies of capacity per bus on the study's map ─────────


def _bus(
    rng: random.Random,
    name: str,
    point: tuple[float, float] | None,
    carriers: list[str],
    *,
    scale: float = 1.0,
) -> dict[str, Any]:
    capacity = {
        c: round(rng.uniform(0.5, 30) * scale, 2)
        for c in carriers
        if rng.random() > 0.2  # noqa: PLR2004 a fifth of the carriers absent
    }
    bus: dict[str, Any] = {"name": name, "capacity": capacity or {carriers[0]: 1.0}}
    if point is not None:
        bus["lon"], bus["lat"] = point
    return bus


def _capacity_map_row(rng: random.Random) -> dict[str, Any]:
    six = ["onwind", "offwind-ac", "solar", "nuclear", "CCGT", "battery"]
    centroids = _centroids()
    basemap = templates.basemap()
    core = ["DE", "FR", "GB", "ES", "IT", "PL"]
    scales = {"DE": 2.2, "FR": 1.8, "GB": 1.5, "ES": 1.2, "IT": 1.3, "PL": 0.8}
    six_buses = [_bus(rng, c, centroids[c], six, scale=scales[c]) for c in core]
    thirty = [c for c in _COUNTRIES if c in centroids]
    thirty_buses = [_bus(rng, c, centroids[c], list(_CARRIERS[:10])) for c in thirty]
    regions = {
        "type": "FeatureCollection",
        "features": [f for f in basemap["features"] if f["properties"]["name"] in core],
    }
    prices = {c: round(rng.uniform(45, 95), 1) for c in core}
    return _row(
        "fig-capacity-map",
        "The primary scenario's optimised fleet: a pie of capacity by carrier "
        "at every bus, sized by its total, over the study's regions on a map.",
        [
            _drawn(
                "Six country buses",
                "The intended shape: one pie per country, the map framed on "
                "the buses, the outline for context.",
                "capacity_map",
                {"buses": six_buses},
            ),
            _drawn(
                "Thirty country buses",
                "Small countries' pies overlap their neighbours' at this "
                "scale; the legend scrolls past ten carriers.",
                "capacity_map",
                {"buses": thirty_buses},
            ),
            _drawn(
                "Regions coloured by a metric",
                "The regions the analyst read from the checkout, shaded by "
                "the average electricity price, pies on top.",
                "capacity_map",
                {
                    "buses": six_buses,
                    "regions": regions,
                    "region_values": prices,
                    "region_label": "Average price",
                    "region_unit": "EUR/MWh",
                },
            ),
            _drawn(
                "No coordinates",
                "Buses without a position cannot be placed: the fleet falls "
                "back to stacked bars per bus.",
                "capacity_map",
                {"buses": [_bus(rng, c, None, six) for c in core]},
            ),
        ],
    )


# ── fig-energy-flows: sankey ──────────────────────────────────────────────


def _links(triples: list[tuple[str, str, float]]) -> list[dict[str, Any]]:
    return [{"source": s, "target": t, "value": v} for s, t, v in triples]


def _energy_flows_row(rng: random.Random) -> dict[str, Any]:
    # Storage is two nodes, charging as a sink and discharging as a source:
    # a sankey is a DAG, so a store drawn as one node with a link each way
    # is the refused variant below, and nothing else.
    small_links: list[tuple[str, str, float]] = [
        ("onwind", "electricity", 310.0),
        ("solar", "electricity", 190.0),
        ("nuclear", "electricity", 120.0),
        ("CCGT", "electricity", 80.0),
        ("battery discharging", "electricity", 34.0),
        ("electricity", "demand", 660.0),
        ("electricity", "losses", 34.0),
        ("electricity", "battery charging", 40.0),
    ]
    supply = list(_CARRIERS[:12])
    demand = [
        "residential electricity",
        "services electricity",
        "industry electricity",
        "rail transport",
        "battery electric vehicles",
        "electrolysis for hydrogen production",
        "transmission and distribution losses",
        "curtailment",
    ]
    large_links: list[tuple[str, str, float]] = [
        (carrier, "AC bus" if i % 3 else "DC bus", round(rng.uniform(5, 200), 1))
        for i, carrier in enumerate(supply)
    ]
    large_links.append(("DC bus", "AC bus", 210.0))
    large_links.append(("AC bus", "low voltage", 620.0))
    large_links.extend(
        ("low voltage" if i % 2 else "AC bus", d, round(rng.uniform(10, 150), 1))
        for i, d in enumerate(demand)
    )
    large_links.append(("electrolysis for hydrogen production", "H2 store", 60.0))
    cyclic_links = [
        link for link in small_links if "battery" not in link[0] + link[1]
    ] + [("electricity", "battery", 40.0), ("battery", "electricity", 34.0)]
    dominant_links: list[tuple[str, str, float]] = [
        ("onwind", "electricity", 4800.0),
        ("solar", "electricity", 3.0),
        ("nuclear", "electricity", 2.0),
        ("CCGT", "electricity", 1.5),
        ("battery discharging", "electricity", 0.3),
        ("electricity", "demand", 4790.0),
        ("electricity", "losses", 15.0),
        ("electricity", "battery charging", 0.4),
    ]
    return _row(
        "fig-energy-flows",
        "The primary scenario's energy balance as a sankey: supply carriers "
        "on the left, demand and losses on the right, links in TWh.",
        [
            _drawn(
                "Nine nodes",
                "The intended shape, storage split into a charging sink and a "
                "discharging source.",
                "sankey",
                {"links": _links(small_links)},
            ),
            _drawn(
                "Twenty-five nodes with long names",
                "Sector demand names on the right are truncated to the margin "
                "the template reserves for them; the card grows with the nodes.",
                "sankey",
                {"links": _links(large_links)},
            ),
            _drawn(
                "A cycle",
                "Storage as one node with a link each way: the template refuses "
                "it and names the cycle, so the analyst fixes the data instead "
                "of the card showing a render failure.",
                "sankey",
                {"links": _links(cyclic_links)},
            ),
            _drawn(
                "One dominant link",
                "Every other flow collapses to a hairline beside it and their "
                "labels stack.",
                "sankey",
                {"links": _links(dominant_links)},
            ),
        ],
    )


# ── fig-dispatch-weeks: the energy balance over time ─────────────────────


def _supply(rng: random.Random, carrier: str, diurnal: float) -> float:
    """One carrier's output in a snapshot: solar by daylight, wind by chance."""
    if carrier == "solar":
        return round(60 * diurnal * rng.uniform(0.7, 1.0), 1)
    if carrier.startswith(("onwind", "offwind")):
        return round(rng.uniform(10, 80), 1)
    if carrier == "nuclear":
        return 30.0
    return round(rng.uniform(0, 25), 1)


def _balance_data(
    rng: random.Random,
    *,
    snapshots: int,
    step_hours: int,
    carriers: list[str],
    withdrawal: bool = True,
) -> dict[str, Any]:
    start = pd.Timestamp("2013-01-07")
    stamps: list[str] = []
    supply: dict[str, list[float]] = {c: [] for c in carriers}
    load: list[float] = []
    charging: list[float] = []
    exports: list[float] = []
    for i in range(snapshots):
        ts = start + pd.Timedelta(hours=i * step_hours)
        diurnal = max(0.0, 1 - abs(ts.hour - 13) / 7)
        stamps.append(ts.strftime("%Y-%m-%dT%H:%M"))
        total = 0.0
        for carrier in carriers:
            value = _supply(rng, carrier, diurnal)
            supply[carrier].append(value)
            total += value
        charge = round(15 * diurnal * rng.uniform(0.5, 1.0), 1)
        export = round(total * rng.uniform(0.02, 0.08), 1)
        charging.append(charge)
        exports.append(export)
        load.append(round(max(0.0, total - charge - export), 1))
    data: dict[str, Any] = {"snapshots": stamps, "supply": supply, "unit": "GW"}
    if withdrawal:
        data["withdrawal"] = {
            "load": load,
            "battery charging": charging,
            "exports": exports,
        }
    return data


def _dispatch_row(rng: random.Random) -> dict[str, Any]:
    six = ["nuclear", "onwind", "offwind-ac", "solar", "CCGT", "battery discharging"]
    return _row(
        "fig-dispatch-weeks",
        "The primary scenario's energy balance over time: supply stacked "
        "above a shared time axis, withdrawal stacked below it, one slider.",
        [
            _drawn(
                "One hourly week",
                "The intended shape: supply up, demand, charging and exports "
                "down, the crosshair spanning both.",
                "energy_balance",
                _balance_data(rng, snapshots=168, step_hours=1, carriers=six),
            ),
            _drawn(
                "A three-hourly year",
                "2920 snapshots: dense until the slider is narrowed, but the "
                "time axis labels stay readable.",
                "energy_balance",
                _balance_data(rng, snapshots=2920, step_hours=3, carriers=six),
            ),
            _drawn(
                "An hourly year",
                "8760 snapshots is over the template's cap: it refuses and "
                "tells the analyst to aggregate first.",
                "energy_balance",
                _balance_data(rng, snapshots=8760, step_hours=1, carriers=six),
            ),
            _drawn(
                "Supply only",
                "No withdrawal given: a single stack over the time axis.",
                "energy_balance",
                _balance_data(
                    rng, snapshots=168, step_hours=1, carriers=six, withdrawal=False
                ),
            ),
        ],
    )


# ── fig-conversion-graph: what converts into what ────────────────────────

# The carrier-level structure of a presolved sector-coupled pypsa-eur
# network (base_s_50, 2030, heat, transport, biomass, industry, agriculture,
# distribution grid), read off n.links' ports: `name: inputs -> outputs`,
# bus0 and every negative-efficiency port an input, the other ports outputs.
_CONVERSIONS = (
    "BEV charger: low voltage -> EV battery",
    "CCGT: gas -> AC, co2",
    "Fischer-Tropsch: H2, co2 stored -> oil, urban central heat",
    "H2 Electrolysis: AC -> H2, urban central heat",
    "HVC to air: non-sequestered HVC -> co2",
    "Haber-Bosch: AC, H2 -> NH3, urban central heat",
    "OCGT: gas -> AC, co2",
    "OCGT methanol: methanol -> AC, co2",
    "SMR: gas -> H2, co2",
    "SMR CC: gas -> H2, co2, co2 stored",
    "Sabatier: H2, co2 stored -> gas, urban central heat",
    "V2G: EV battery -> low voltage",
    "agriculture machinery oil: oil -> agriculture machinery oil, co2",
    "ammonia cracker: NH3 -> H2",
    "battery charger: AC -> battery",
    "battery discharger: battery -> AC",
    "biogas to gas: biogas, co2 -> gas",
    "biomass to liquid: solid biomass, co2 -> oil",
    "biomass-to-methanol: solid biomass, co2 -> methanol",
    "co2 sequestered: co2 stored -> co2 sequestered",
    "coal for industry: coal -> coal for industry, co2",
    "electricity distribution grid: AC -> low voltage",
    "electrobiofuels: solid biomass, H2, co2 -> oil",
    "gas for industry: gas -> gas for industry, co2",
    "gas for industry CC: gas -> gas for industry, co2, co2 stored",
    "heat100-200 industry electric boiler steam: AC -> heat100-200 industry",
    "heat100-200 industry gas: gas -> heat100-200 industry, co2",
    "heat100-200 industry gas CC: gas -> heat100-200 industry, co2 stored, co2",
    (
        "heat100-200 industry industrial heat pump high temperature: "
        "low voltage -> heat100-200 industry"
    ),
    (
        "heat100-200 industry solid biomass: "
        "solid biomass for industry -> heat100-200 industry"
    ),
    (
        "heat100-200 industry solid biomass CC: "
        "solid biomass for industry, co2, co2 stored -> heat100-200 industry"
    ),
    "heat200-500 industry gas: gas -> heat200-500 industry, co2",
    "heat200-500 industry gas CC: gas -> heat200-500 industry, co2 stored, co2",
    "heat200-500 industry hydrogen: H2 -> heat200-500 industry",
    (
        "heat200-500 industry solid biomass: "
        "solid biomass for industry -> heat200-500 industry"
    ),
    (
        "heat200-500 industry solid biomass CC: "
        "solid biomass for industry, co2 -> heat200-500 industry, co2 stored"
    ),
    "heat>500 industry gas: gas -> heat>500 industry, co2",
    "heat>500 industry gas CC: gas -> heat>500 industry, co2 stored, co2",
    "heat>500 industry hydrogen: H2 -> heat>500 industry",
    "home battery charger: low voltage -> home battery",
    "home battery discharger: home battery -> low voltage",
    "industry methanol: methanol -> industry methanol, co2",
    "kerosene for aviation: oil -> kerosene for aviation, co2",
    "land transport oil: oil -> land transport oil, co2",
    "methanolisation: H2, AC, co2 stored -> methanol, urban central heat",
    "naphtha for industry: oil -> naphtha for industry, process emissions",
    "oil refining: oil primary -> oil, co2",
    "process emissions: process emissions -> co2",
    "process emissions CC: process emissions -> co2, co2 stored",
    "rural air heat pump: low voltage -> rural heat",
    "rural biomass boiler: solid biomass -> rural heat",
    "rural gas boiler: gas -> rural heat, co2",
    "rural ground heat pump: low voltage -> rural heat",
    "shipping methanol: methanol -> shipping methanol, co2",
    "shipping oil: oil -> shipping oil, co2",
    "solid biomass for industry: solid biomass -> solid biomass for industry",
    (
        "solid biomass for industry CC: "
        "solid biomass, co2 -> solid biomass for industry, co2 stored"
    ),
    "unsustainable bioliquids: unsustainable bioliquids, co2 -> oil",
    "urban central air heat pump: low voltage -> urban central heat",
    "urban central gas CHP: gas -> AC, urban central heat, co2",
    "urban central gas CHP CC: gas -> AC, urban central heat, co2, co2 stored",
    "urban central gas boiler: gas -> urban central heat, co2",
    "urban central solid biomass CHP: solid biomass -> AC, urban central heat",
    (
        "urban central solid biomass CHP CC: "
        "solid biomass, co2 -> AC, urban central heat, co2 stored"
    ),
    "urban decentral air heat pump: low voltage -> urban decentral heat",
    "urban decentral biomass boiler: solid biomass -> urban decentral heat",
    "urban decentral gas boiler: gas -> urban decentral heat, co2",
)
# (generator carrier, bus carrier) and (store or storage-unit carrier, bus
# carrier) of the same network. A store mostly carries its bus's name.
_GENERATORS = (
    ("biogas", "biogas"),
    ("co2-ets", "co2"),
    ("coal", "coal"),
    ("gas", "gas"),
    ("nuclear", "AC"),
    ("offwind-ac", "AC"),
    ("offwind-dc", "AC"),
    ("offwind-float", "AC"),
    ("oil primary", "oil primary"),
    ("onwind", "AC"),
    ("ror", "AC"),
    ("rural heat vent", "rural heat"),
    ("rural solar thermal", "rural heat"),
    ("solar", "AC"),
    ("solar rooftop", "low voltage"),
    ("solar-hsat", "AC"),
    ("solid biomass", "solid biomass"),
    ("unsustainable biogas", "biogas"),
    ("unsustainable bioliquids", "unsustainable bioliquids"),
    ("unsustainable solid biomass", "solid biomass"),
    ("urban central heat vent", "urban central heat"),
    ("urban central solar thermal", "urban central heat"),
    ("urban decentral heat vent", "urban decentral heat"),
    ("urban decentral solar thermal", "urban decentral heat"),
)
_STORAGE = (
    ("PHS", "AC"),
    ("hydro", "AC"),
    ("EV battery", "EV battery"),
    ("H2 Store", "H2"),
    ("ammonia store", "NH3"),
    ("battery", "battery"),
    ("co2 sequestered", "co2 sequestered"),
    ("co2 stored", "co2 stored"),
    ("coal", "coal"),
    ("gas", "gas"),
    ("home battery", "home battery"),
    ("methanol", "methanol"),
    ("non-sequestered HVC", "non-sequestered HVC"),
    ("oil", "oil"),
)
_BUS_SECTORS = _sectors(
    Power=["AC", "low voltage", "battery", "home battery"],
    Heat=["urban central heat", "urban decentral heat", "rural heat"],
    Hydrogen=["H2", "NH3"],
    Fuels=[
        "gas",
        "biogas",
        "oil",
        "oil primary",
        "coal",
        "methanol",
        "solid biomass",
        "unsustainable bioliquids",
    ],
    Industry=[
        "heat100-200 industry",
        "heat200-500 industry",
        "heat>500 industry",
        "gas for industry",
        "coal for industry",
        "solid biomass for industry",
        "industry methanol",
        "naphtha for industry",
        "process emissions",
        "non-sequestered HVC",
    ],
    Transport=[
        "EV battery",
        "land transport oil",
        "shipping oil",
        "shipping methanol",
        "kerosene for aviation",
        "agriculture machinery oil",
    ],
    Carbon=["co2", "co2 stored", "co2 sequestered"],
)


def _conversion_links(specs: tuple[str, ...]) -> list[dict[str, Any]]:
    """`name: a, b -> c, d` lines as the template's link payloads."""
    links = []
    for spec in specs:
        name, ports = spec.split(": ", 1)
        inputs, outputs = ports.split(" -> ")
        links.append(
            {
                "name": name,
                "inputs": inputs.split(", "),
                "outputs": outputs.split(", "),
            }
        )
    return links


def _conversion_payload(
    *, buses: set[str] | None = None, sectors: bool = True
) -> dict[str, Any]:
    """The network's structure, restricted to the components on `buses`."""
    links = _conversion_links(_CONVERSIONS)
    generators = [{"name": g, "bus": b} for g, b in _GENERATORS]
    storage = [{"name": s, "bus": b} for s, b in _STORAGE]
    if buses is not None:
        links = [
            link
            for link in links
            if set(link["inputs"]) | set(link["outputs"]) <= buses
        ]
        generators = [g for g in generators if g["bus"] in buses]
        storage = [s for s in storage if s["bus"] in buses]
    return {
        "generators": generators,
        "storage": storage,
        "links": links,
        "sectors": _BUS_SECTORS if sectors else {},
    }


def _conversion_graph_row() -> dict[str, Any]:
    power_heat = {
        "AC",
        "low voltage",
        "battery",
        "gas",
        "solid biomass",
        "H2",
        "co2",
        "urban central heat",
        "urban decentral heat",
        "rural heat",
    }
    electricity_only = {
        "generators": [
            {"name": g, "bus": "AC"}
            for g in ("onwind", "offwind-ac", "offwind-dc", "solar", "ror", "nuclear")
        ],
        "storage": [
            {"name": s, "bus": "AC"} for s in ("PHS", "hydro", "battery", "H2")
        ],
        "links": [],
        "sectors": {"AC": "Power"},
    }
    return _row(
        "fig-conversion-graph",
        "How the network converts energy between carriers: bus carriers as "
        "hubs, each link carrier a node between the carriers it draws from "
        "and feeds, generators as leaves into their bus, storage cycling "
        "with its bus. Fill is the sector, edges name the bus carrier they "
        "touch.",
        [
            _drawn(
                "Sector-coupled network",
                "The whole presolved network, 145 nodes: dense in the middle "
                "where gas, electricity and co2 meet; labels that overlap are "
                "hidden until the reader zooms.",
                "conversion_graph",
                _conversion_payload(),
            ),
            _drawn(
                "Power and heat",
                "The heat-related slice: heat pumps and boilers sit between "
                "electricity or gas and the three heat carriers, CHPs feed both.",
                "conversion_graph",
                _conversion_payload(buses=power_heat),
            ),
            _drawn(
                "One bus",
                "An electricity-only network: everything hangs off AC, storage "
                "with an edge each way, no link nodes.",
                "conversion_graph",
                electricity_only,
            ),
            _drawn(
                "No sectors given",
                "The same slice without a sector map: every node falls into "
                "'other' and the legend is one grey entry.",
                "conversion_graph",
                _conversion_payload(buses=power_heat, sectors=False),
            ),
        ],
    )


# ── fig-extra: the ad-hoc shapes the guide recommends ─────────────────────


def _heatmap(rng: random.Random) -> dict[str, Any]:
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    rows = [
        [
            hour,
            day,
            round(rng.uniform(20, 140) * (0.6 if day in ("Sat", "Sun") else 1), 1),
        ]
        for day in days
        for hour in range(24)
    ]
    option = {
        "dataset": [{"id": "prices"}],
        "tooltip": {"trigger": "item", "formatter": "{b}: {c} EUR/MWh"},
        "xAxis": {"type": "category", "name": "Hour"},
        "yAxis": {"type": "category", "name": "Day"},
        "visualMap": {
            "min": 0,
            "max": 140,
            "calculable": True,
            "orient": "horizontal",
            "left": "center",
            "bottom": 0,
        },
        "series": [
            {
                "type": "heatmap",
                "name": "Price",
                "datasetId": "prices",
                "encode": {"x": "hour", "y": "day", "value": "price"},
            }
        ],
    }
    return _spec(option, {"prices": _dataset(["hour", "day", "price"], rows)})


def _dual_axis(rng: random.Random) -> dict[str, Any]:
    techs = ["onwind", "offwind-ac", "solar", "nuclear", "CCGT", "OCGT"]
    rows = [
        [t, round(rng.uniform(400, 6000), 0), round(rng.uniform(30, 120), 1)]
        for t in techs
    ]
    option = {
        "dataset": [{"id": "costs"}],
        "tooltip": {"trigger": "axis"},
        "legend": {"data": ["Investment", "LCOE"], "bottom": 0},
        "xAxis": {"type": "category"},
        "yAxis": [
            {"type": "value", "name": "EUR/kW"},
            {"type": "value", "name": "EUR/MWh"},
        ],
        "series": [
            {
                "type": "bar",
                "name": "Investment",
                "datasetId": "costs",
                "encode": {"x": "technology", "y": "investment"},
            },
            {
                "type": "line",
                "name": "LCOE",
                "yAxisIndex": 1,
                "datasetId": "costs",
                "encode": {"x": "technology", "y": "lcoe"},
            },
        ],
    }
    return _spec(
        option, {"costs": _dataset(["technology", "investment", "lcoe"], rows)}
    )


def _scatter(rng: random.Random) -> dict[str, Any]:
    rows = [
        [round(rng.uniform(0.05, 0.55), 3), round(rng.uniform(20, 160), 1)]
        for _ in range(50)
    ]
    option = {
        "dataset": [{"id": "obs"}],
        "tooltip": {"trigger": "item", "formatter": "{c}"},
        "xAxis": {"type": "value", "name": "Capacity factor"},
        "yAxis": {"type": "value", "name": "EUR/MWh"},
        "series": [
            {
                "type": "scatter",
                "name": "onwind",
                "symbolSize": 8,
                "datasetId": "obs",
                "encode": {"x": "capacity_factor", "y": "price"},
            }
        ],
    }
    return _spec(option, {"obs": _dataset(["capacity_factor", "price"], rows)})


def _pie(rng: random.Random) -> dict[str, Any]:
    carriers = list(_CARRIERS[:10])
    rows = [[c, round(rng.uniform(1, 200), 1)] for c in carriers]
    option = {
        "dataset": [{"id": "mix"}],
        "tooltip": {"trigger": "item", "formatter": "{b}: {c} TWh ({d}%)"},
        "legend": {"bottom": 0},
        "series": [
            {
                "type": "pie",
                "name": "Supply mix",
                "radius": ["35%", "65%"],
                "datasetId": "mix",
                "encode": {"itemName": "carrier", "value": "twh"},
            }
        ],
    }
    return _spec(option, {"mix": _dataset(["carrier", "twh"], rows)})


def _extra_row(rng: random.Random) -> dict[str, Any]:
    return _row(
        "fig-extra",
        "The one chart the analyst still writes by hand when the user asks "
        "for something past the four results charts; the guide's shapes with "
        "the client's house defaults.",
        [
            _variant(
                "Heatmap with a visualMap",
                "Hour by day price heatmap; the visualMap slider takes the "
                "legend's place at the bottom.",
                _heatmap(rng),
            ),
            _variant(
                "Bar and line on two axes",
                "Investment bars against an LCOE line on a second y axis.",
                _dual_axis(rng),
            ),
            _variant(
                "Scatter",
                "Fifty points sized in pixels, not by the data range.",
                _scatter(rng),
            ),
            _variant(
                "Pie",
                "Ten slices read from a dataset: each slice takes its "
                "carrier's colour and display name.",
                _pie(rng),
            ),
        ],
    )


# ── the failure surfaces ──────────────────────────────────────────────────


def _failures_row() -> dict[str, Any]:
    unknown = _spec(
        {
            "dataset": [{"id": "missing"}],
            "xAxis": {"type": "category"},
            "yAxis": {"type": "value"},
            "series": [
                {
                    "type": "bar",
                    "name": "onwind",
                    "datasetId": "missing",
                    "encode": {"x": "c", "y": "v"},
                }
            ],
        },
        {},
    )
    empty = _spec(
        {
            "dataset": [{"id": "none"}],
            "xAxis": {"type": "category"},
            "yAxis": {"type": "value", "name": "GW"},
            "legend": {"bottom": 0},
            "series": [
                {
                    "type": "bar",
                    "name": "onwind",
                    "datasetId": "none",
                    "encode": {"x": "carrier", "y": "gw"},
                }
            ],
        },
        {"none": _dataset(["carrier", "gw"], [])},
    )
    return _row(
        "render failures",
        "What the chat shows when a figure cannot render: a spec that slipped "
        "past the server, and one with no rows.",
        [
            _variant(
                "Unresolved dataset id",
                "The validator rejects this; modelled here as a spec that got "
                "through. The client's bind throws and the card shows "
                '"Could not load this figure."',
                unknown,
                validated=False,
            ),
            _variant(
                "No rows",
                "A valid spec whose dataset is empty: axes and a legend "
                "around nothing.",
                empty,
            ),
        ],
    )


# ── the gallery ───────────────────────────────────────────────────────────


@functools.cache
def gallery() -> list[dict[str, Any]]:
    """Every row of the gallery, built once per process."""
    rng = random.Random(_SEED)  # noqa: S311 deterministic fixture data, not security
    return [
        _assumptions_row(),
        _result_row(rng),
        _capacity_map_row(rng),
        _energy_flows_row(rng),
        _dispatch_row(rng),
        _conversion_graph_row(),
        _extra_row(rng),
        _failures_row(),
    ]
