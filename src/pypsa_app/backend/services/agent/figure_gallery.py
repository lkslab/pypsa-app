"""The figure gallery: every chart the app can draw, under production inputs.

One row per chart the assistant produces (the app-drawn `fig-assumptions`,
the results analyst's four anchors, the two cost charts and the three
line-chart kinds it draws at `fig-extra` and the free-form `fig-extra`
shapes) plus one row for the failure surfaces, each row holding a few
variants of the same chart with the inputs a real study hands it: many
categories, long technology names, missing values, extra horizons, a sankey
cycle, a year of hourly snapshots. The Figures workspace tab renders them
through the same client path a chat figure takes, so what the gallery shows
is what a session shows.

Pure and deterministic: the specs are built once per process and cached.
The standard charts go through the figure templates the analyst's
`draw_figure` tool and the assumptions service use, never a copy of their
layout; an input a template refuses is shown as the refusal text the analyst
would have read. Every variant except the flagged failure one passes
`validate_figure`, the check every model-authored figure passes.
"""

from __future__ import annotations

import functools
import itertools
import json
import math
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
from pypsa_app.backend.services.agent.figure_templates import FigureTemplateError
from pypsa_app.backend.services.agent.figures import FIGURE_JSON_MAX_BYTES
from pypsa_app.backend.services.figures.spec import validate_figure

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
                "The default plan for a study whose specs settles the "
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
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"]
    months += ["Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    periods = {
        "categories": [f"{m} · {n}" for n in ("today", "500") for m in months],
        "series": [
            {"name": use, "data": [round(rng.uniform(5, 120), 1) for _ in range(24)]}
            for use in ("Power", "Heat", "Industry", "Other")
        ],
        "unit": "MW",
    }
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
                "Brownfield and model investment",
                "The capacity chart's shape: every bar in its carrier's colour, "
                "the brownfield bar full and the model investment bar shaded, "
                "grey swatches in the legend.",
                "grouped_bars",
                {
                    **_result_data(
                        rng, six, ["brownfield", "model investment"], unit="GW"
                    ),
                    "colour_by": "category",
                },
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
            _drawn(
                "Periods as groups, refused",
                "Twenty-four month-and-network groups of four bars: time goes "
                "on a time axis, and the refusal says which kinds carry it.",
                "grouped_bars",
                periods,
            ),
        ],
    )


# ── fig-cost-breakdown, fig-cost-treemap: system cost by carrier ──────────

# Cost components of a sector-coupled pypsa-eur study by the sector of the
# bus they serve, in ids the client's registry names (the generic heat ids:
# the registry collapses pypsa-eur's urban/rural prefixes as its nice names
# do). `_sectors` keeps insertion order, so the keys list in sector order.
_COST_SECTORS = _sectors(
    Power=[
        "onwind",
        "offwind-ac",
        "offwind-dc",
        "solar",
        "solar rooftop",
        "ror",
        "nuclear",
        "CCGT",
        "OCGT",
        "battery",
        "electricity distribution grid",
    ],
    Heat=[
        "urban central air heat pump",
        "air heat pump",
        "ground heat pump",
        "gas boiler",
        "biomass boiler",
        "resistive heater",
        "water tanks",
        "solar thermal",
    ],
    Hydrogen=[
        "H2 Electrolysis",
        "H2 Fuel Cell",
        "H2 Store",
        "H2 pipeline",
        "SMR",
        "SMR CC",
        "Haber-Bosch",
    ],
    Fuels=[
        "Fischer-Tropsch",
        "Sabatier",
        "methanolisation",
        "biogas to gas",
        "biomass to liquid",
        "gas",
        "oil",
        "solid biomass",
    ],
    Industry=[
        "gas for industry",
        "coal for industry",
        "solid biomass for industry",
        "process emissions CC",
        "naphtha for industry",
    ],
    Transport=["BEV charger", "V2G", "land transport oil", "kerosene for aviation"],
    Carbon=["DAC", "co2 stored", "co2 sequestered"],
)
# Fourteen more of the same network, for the crowded treemap.
_COST_SECTORS_MORE = _sectors(
    Power=[
        "offwind-float",
        "solar-hsat",
        "hydro",
        "PHS",
        "home battery",
        "urban central gas CHP",
    ],
    Heat=["urban central gas boiler"],
    Hydrogen=["H2 pipeline retrofitted", "ammonia cracker"],
    Fuels=["electrobiofuels", "oil refining"],
    Industry=["gas for industry CC"],
    Transport=["shipping methanol", "land transport EV"],
)


def _cost_components(
    rng: random.Random,
    carriers: list[str],
    scenarios: list[str],
    *,
    scale: list[float] | None = None,
    revenue: str | None = None,
) -> dict[str, Any]:
    """A cost_breakdown payload: each carrier's cost per scenario.

    `scale` multiplies every component of a scenario (a sweep whose total
    falls), `revenue` names a carrier whose values are negated.
    """
    factors = scale or [1.0] * len(scenarios)
    base = {carrier: rng.uniform(0.5, 30) for carrier in carriers}
    components = []
    for carrier in carriers:
        values = [
            round(base[carrier] * rng.uniform(0.8, 1.2) * factors[i], 2)
            for i in range(len(scenarios))
        ]
        if carrier == revenue:
            values = [-v for v in values]
        components.append({"name": carrier, "data": values})
    return {"scenarios": scenarios, "components": components, "unit": "bn EUR/a"}


def _cost_items(rng: random.Random, sectors: dict[str, str]) -> list[dict[str, Any]]:
    """Treemap items, log-normal so a few carriers dominate as they do."""
    return [
        {
            "name": carrier,
            "sector": sector,
            "value": round(rng.lognormvariate(1.2, 0.9), 2),
        }
        for carrier, sector in sectors.items()
    ]


def _cost_breakdown_row() -> dict[str, Any]:
    rng = random.Random(_SEED + 4)  # noqa: S311 deterministic fixture data, not security
    eight = [
        "onwind",
        "offwind-ac",
        "solar",
        "nuclear",
        "CCGT",
        "OCGT",
        "battery",
        "H2",
    ]
    twenty = list(_COST_SECTORS)[:20]
    sweep = ["co2_0", "co2_50", "co2_100", "co2_200"]
    eight_scenarios = [
        "base",
        "high_gas",
        "low_gas",
        "no_nuclear",
        "no_ccs",
        "high_demand",
        "co2_50",
        "co2_90",
    ]
    long_names = [
        "reference, current policy",
        "high gas price, no nuclear",
        "low gas price, no nuclear",
        "high gas price, nuclear kept",
        "low gas price, nuclear kept",
        "no carbon capture and storage",
        "carbon capture, no sequestration",
        "high electricity demand",
        "low electricity demand",
        "delayed grid expansion",
        "accelerated grid expansion",
        "biomass capped at 2020 use",
        "imports of green hydrogen",
        "imports of synthetic fuels",
    ]
    return _row(
        "fig-cost-breakdown",
        "Total system cost per scenario, one stack per scenario and one "
        "series per carrier, in the order given: a sweep reads left to right.",
        [
            _drawn(
                "Two scenarios, eight carriers",
                "The intended shape: scenario order kept, carriers read their "
                "colours and display names from the registry.",
                "cost_breakdown",
                _cost_components(rng, eight, ["base", "no_nuclear"]),
            ),
            _drawn(
                "A CO2-price sweep",
                "Four scenarios in sweep order, never sorted by total; the "
                "total falls along the sweep and the export revenue hangs "
                "below zero.",
                "cost_breakdown",
                _cost_components(
                    rng,
                    [*twenty, "exports"],
                    sweep,
                    scale=[1.0, 0.93, 0.87, 0.8],
                    revenue="exports",
                ),
            ),
            _drawn(
                "Eight scenarios, sector-coupled",
                "Forty-six carriers, one series each: the legend wraps below "
                "the chart, the bars stay vertical up to twelve scenarios.",
                "cost_breakdown",
                _cost_components(rng, list(_COST_SECTORS), eight_scenarios),
            ),
            _drawn(
                "Fourteen scenarios with long names",
                "Past twelve scenarios, or with a long name, the stacks go "
                "horizontal, the first scenario on top, and the card grows.",
                "cost_breakdown",
                _cost_components(rng, twenty, long_names),
            ),
        ],
    )


def _cost_treemap_row() -> dict[str, Any]:
    rng = random.Random(_SEED + 5)  # noqa: S311 deterministic fixture data, not security
    coupled = _cost_items(rng, _COST_SECTORS)
    power = [item for item in coupled if item["sector"] == "Power"]
    sixty = _cost_items(rng, {**_COST_SECTORS, **_COST_SECTORS_MORE})
    revenues = {"co2 sequestered", "V2G", "H2 Store"}
    with_revenues = [
        {**item, "value": -item["value"]} if item["name"] in revenues else item
        for item in coupled
    ]
    unit = "bn EUR/a"
    return _row(
        "fig-cost-treemap",
        "One scenario's system cost as a treemap: a rectangle per sector, "
        "the carriers inside it sized by cost; click a sector to zoom in.",
        [
            _drawn(
                "Sector-coupled, by carrier",
                "Seven sectors with neutral headers; every carrier cell takes "
                "its registry colour and display name.",
                "cost_treemap",
                {"items": coupled, "unit": unit, "colour_by": "carrier"},
            ),
            _drawn(
                "Sector-coupled, by sector",
                "The same numbers with header and cells in the sector's "
                "palette colour; hairline borders separate the cells.",
                "cost_treemap",
                {"items": coupled, "unit": unit, "colour_by": "sector"},
            ),
            _drawn(
                "One sector",
                "Power only: a flat treemap of carrier cells, no header band.",
                "cost_treemap",
                {"items": power, "unit": unit, "scenario": "base"},
            ),
            _drawn(
                "Sixty carriers",
                "The crowded case: slivers below the visible minimum are "
                "hidden and labels truncate; zoom into a sector to read them.",
                "cost_treemap",
                {"items": sixty, "unit": unit},
            ),
            _drawn(
                "Costs and revenues",
                "Three components below zero: the revenues get a second "
                "treemap titled below the cost one, on its own scale, and "
                "the tooltip names the panel.",
                "cost_treemap",
                {"items": with_revenues, "unit": unit, "scenario": "base"},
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
                "scale; the legend wraps below the map.",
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
    ]
    # Balanced through the buses, so every column spans the same height.
    large_links: list[tuple[str, str, float]] = [
        (carrier, "AC bus" if i % 3 else "DC bus", round(rng.uniform(5, 200), 1))
        for i, carrier in enumerate(supply)
    ]
    into_dc = round(sum(v for _s, t, v in large_links if t == "DC bus"), 1)
    into_ac = round(sum(v for _s, _t, v in large_links), 1)
    large_links.append(("DC bus", "AC bus", into_dc))
    weights = [rng.uniform(10, 150) for _ in demand]
    shares = [round(w * into_ac / sum(weights), 1) for w in weights]
    shares[-1] = round(into_ac - sum(shares[:-1]), 1)
    withdrawals = [
        ("low voltage" if i % 2 else "AC bus", d, share)
        for i, (d, share) in enumerate(zip(demand, shares, strict=True))
    ]
    into_lv = round(sum(v for s, _t, v in withdrawals if s == "low voltage"), 1)
    large_links.append(("AC bus", "low voltage", into_lv))
    large_links.extend(withdrawals)
    h2 = next(v for _s, t, v in withdrawals if t.startswith("electrolysis"))
    large_links.append(("electrolysis for hydrogen production", "H2 store", h2))
    # Curtailment is availability that never reaches a bus: it leaves the
    # renewables, and the template parks it in the column after them.
    renewables = [c for c in supply if c.startswith(("onwind", "offwind", "solar"))]
    large_links.extend(
        (carrier, "curtailment", value)
        for carrier, value in zip(renewables, (18.0, 9.5, 12.0, 4.0, 7.5), strict=False)
    )
    # One sector's supply chain, the rest of the network ignored: multi-input
    # converters, carriers as middle columns, losses leaving the converters.
    heat_links: list[tuple[str, str, float]] = [
        ("electricity", "air heat pump", 120.0),
        ("ambient heat", "air heat pump", 260.0),
        ("electricity", "resistive heater", 30.0),
        ("gas", "gas boiler", 220.0),
        ("solid biomass", "biomass CHP", 90.0),
        ("solar thermal", "residential decentral heat", 25.0),
        ("air heat pump", "urban central heat", 200.0),
        ("air heat pump", "residential decentral heat", 180.0),
        ("resistive heater", "urban central heat", 30.0),
        ("gas boiler", "residential decentral heat", 200.0),
        ("gas boiler", "losses", 20.0),
        ("biomass CHP", "urban central heat", 60.0),
        ("biomass CHP", "losses", 30.0),
        ("urban central heat", "residential space heat", 150.0),
        ("urban central heat", "services heat", 100.0),
        ("urban central heat", "losses", 40.0),
        ("residential decentral heat", "residential space heat", 300.0),
        ("residential decentral heat", "residential water heat", 105.0),
    ]
    aviation_links: list[tuple[str, str, float]] = [
        ("electricity", "electrolysis", 150.0),
        ("electrolysis", "hydrogen", 105.0),
        ("electrolysis", "losses", 45.0),
        ("hydrogen", "Fischer-Tropsch", 105.0),
        ("Fischer-Tropsch", "kerosene", 75.0),
        ("Fischer-Tropsch", "losses", 30.0),
        ("oil", "oil refining", 220.0),
        ("oil refining", "kerosene", 200.0),
        ("oil refining", "losses", 20.0),
        ("solid biomass", "biomass-to-liquids", 60.0),
        ("biomass-to-liquids", "kerosene", 25.0),
        ("biomass-to-liquids", "losses", 35.0),
        ("kerosene", "domestic aviation", 60.0),
        ("kerosene", "international aviation", 240.0),
    ]
    cyclic_links = [
        link for link in small_links if "battery" not in link[0] + link[1]
    ] + [("electricity", "battery", 40.0), ("battery", "electricity", 34.0)]
    # What `energy_flows` draws for one bus carrier: its sources and uses
    # with one hop beyond each, the bus on both outer sides drawn twice.
    gas_links: list[tuple[str, str, float]] = [
        ("gas supply", "gas", 4250.0),
        ("biogas", "biogas to gas", 145.0),
        ("biogas to gas", "gas", 130.6),
        ("from H2", "Sabatier", 60.0),
        ("Sabatier", "gas", 48.0),
        ("gas store discharging", "gas", 210.0),
        ("gas", "CCGT", 1650.0),
        ("CCGT", "electricity", 940.0),
        ("gas", "urban central gas CHP", 620.0),
        ("urban central gas CHP", "electricity", 250.0),
        ("urban central gas CHP", "urban central heat", 300.0),
        ("gas", "rural gas boiler", 780.0),
        ("rural gas boiler", "rural heat", 700.0),
        ("gas", "gas for industry", 905.0),
        ("gas", "SMR", 470.0),
        ("SMR", "to H2", 350.0),
        ("gas", "gas store charging", 213.6),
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
                "the template reserves for them; the card grows with the nodes. "
                "Curtailment leaves the renewables and sits beside the buses.",
                "sankey",
                {"links": _links(large_links)},
            ),
            _drawn(
                "Heat supply only",
                "One sector traced upstream, the rest of the network ignored: a "
                "heat pump with two inflows, heat carriers as a middle column, "
                "one losses node fed from two columns.",
                "sankey",
                {"links": _links(heat_links)},
            ),
            _drawn(
                "Aviation fuel only",
                "A six-column chain to one demand; the fossil route's ribbon "
                "spans three columns. CO2 feedstock is not an energy flow and "
                "is left out.",
                "sankey",
                {"links": _links(aviation_links)},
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
                "One carrier's part",
                "The scoped energy_flows shape: what supplies gas on the left, "
                "what draws from it on the right, one hop beyond each, the "
                "fossil supply beside the upgrader it shares a target with. "
                "H2 feeds Sabatier and takes SMR's output, so it is drawn twice "
                "rather than closing a loop.",
                "sankey",
                {"links": _links(gas_links)},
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
    "BOF: coal -> steel, BOF emission",
    "BOF emission CC: BOF emission, AC -> co2 stored, co2",
    "CH4 liquefaction: gas, AC -> LNG",
    "DRI: AC, DRI reduction agent -> hbi",
    "EAF: AC, hbi -> steel",
    "H2 DRI: H2 -> DRI reduction agent",
    "H2 for shipping: H2 -> shipping",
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
    "biogas to methanol: biogas, co2 -> methanol, urban central heat",
    "biomass to liquid: solid biomass, co2 -> oil, urban central heat",
    "biomass-to-methanol: solid biomass, co2 -> methanol, urban central heat",
    "blue methanol: gas -> methanol, co2, co2 stored",
    "cement emission CC: cement emission, AC -> co2 stored, co2",
    "cement emission vent: cement emission -> co2",
    "cement finishing: clinker, AC -> cement",
    "cement heat biomass: solid biomass, co2 -> cement heat, cement emission",
    "cement heat gas: gas -> cement heat, cement emission",
    "cement heat waste: waste -> cement heat, cement emission",
    "cement kiln: cement heat, gas, AC -> clinker, cement emission",
    "co2 sequestered: co2 stored -> co2 sequestered",
    "coal for industry: coal -> coal for industry, co2",
    "electricity distribution grid: AC -> low voltage",
    "e-bioSNG: solid biomass, H2, co2 -> gas, urban central heat",
    "e-biogas-methanol: biogas, H2, co2 -> methanol, urban central heat",
    "e-biomethanol: solid biomass, H2, co2 -> methanol, urban central heat",
    "electrobiofuels: solid biomass, H2, co2 -> oil, urban central heat",
    "gas for industry: gas -> gas for industry, co2",
    "grey methanol: gas -> methanol, co2",
    "gas for industry CC: gas -> gas for industry, co2, co2 stored",
    "gas DRI: gas -> DRI reduction agent, gas DRI emission",
    "heat100-200 industry electric boiler steam: AC -> heat100-200 industry",
    "heat100-200 industry gas: gas -> heat100-200 industry, co2",
    "heat100-200 industry gas CC: gas -> heat100-200 industry, co2 stored, co2",
    (
        "heat100-200 industry industrial heat pump high temperature: "
        "AC -> heat100-200 industry"
    ),
    ("heat100-200 industry solid biomass: solid biomass -> heat100-200 industry"),
    (
        "heat100-200 industry solid biomass CC: "
        "solid biomass, co2 -> heat100-200 industry, co2 stored"
    ),
    "heat200-500 industry gas: gas -> heat200-500 industry, co2",
    "heat200-500 industry gas CC: gas -> heat200-500 industry, co2 stored, co2",
    "heat200-500 industry hydrogen: H2 -> heat200-500 industry",
    ("heat200-500 industry solid biomass: solid biomass -> heat200-500 industry"),
    (
        "heat200-500 industry solid biomass CC: "
        "solid biomass, co2 -> heat200-500 industry, co2 stored"
    ),
    "heat500+ industry gas: gas -> heat500+ industry, co2",
    "heat500+ industry gas CC: gas -> heat500+ industry, co2 stored, co2",
    "heat500+ industry hydrogen: H2 -> heat500+ industry",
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
    "shipping LNG: LNG -> shipping, co2",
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
    "waste CHP: waste -> AC, urban central heat, co2",
    "waste to air: waste -> co2",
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
        "waste",
        "LNG",
    ],
    Industry=[
        "heat100-200 industry",
        "heat200-500 industry",
        "heat500+ industry",
        "gas for industry",
        "coal for industry",
        "solid biomass for industry",
        "industry methanol",
        "naphtha for industry",
        "process emissions",
        "steel",
        "hbi",
        "DRI reduction agent",
        "cement",
        "clinker",
        "cement heat",
    ],
    Transport=[
        "EV battery",
        "land transport oil",
        "shipping oil",
        "shipping methanol",
        "shipping",
        "kerosene for aviation",
        "agriculture machinery oil",
    ],
    Carbon=[
        "co2",
        "co2 stored",
        "co2 sequestered",
        "BOF emission",
        "gas DRI emission",
        "cement emission",
    ],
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


# ── the line charts ───────────────────────────────────────────────────────
#
# Illustrative numbers, not sourced: the emission histories follow each
# country's shape roughly, the prices are drawn from a few parameters. Each
# row seeds its own generator so the rows before and after keep their
# fixture numbers.

_WEEK_START = "2013-01-14"  # a Monday


def _yearly(
    anchors: dict[int, float], rng: random.Random, *, noise: float = 0.02
) -> tuple[list[int], list[float]]:
    """Yearly values between anchor years: linear in between, a little noise."""
    years = sorted(anchors)
    out_years: list[int] = []
    out: list[float] = []
    for a, b in itertools.pairwise(years):
        for year in range(a, b):
            share = (year - a) / (b - a)
            value = anchors[a] + (anchors[b] - anchors[a]) * share
            jitter = 0.0 if year == a else rng.uniform(-noise, noise)
            out_years.append(year)
            out.append(round(value * (1 + jitter), 1))
    out_years.append(years[-1])
    out.append(anchors[years[-1]])
    return out_years, out


def _pathways(
    region: str,
    rng: random.Random,
    history: dict[int, float],
    projections: list[tuple[str, dict[int, float]]],
) -> dict[str, Any]:
    years, values = _yearly(history, rng)
    return {
        "region": region,
        "history": {"name": "history", "years": years, "data": values},
        "projections": [
            {
                "name": name,
                "years": sorted(points),
                "data": [points[y] for y in sorted(points)],
            }
            for name, points in projections
        ],
        "unit": "MtCO2",
    }


def _emission_pathways_row() -> dict[str, Any]:
    rng = random.Random(_SEED + 1)  # noqa: S311 deterministic fixture data, not security
    germany = _pathways(
        "Germany",
        rng,
        {
            1990: 1050,
            1995: 940,
            2000: 900,
            2005: 870,
            2010: 830,
            2015: 800,
            2019: 730,
            2020: 650,
            2021: 680,
            2023: 620,
            2024: 600,
        },
        [
            ("Current measures", {2030: 480, 2040: 390, 2050: 300}),
            ("Additional measures", {2030: 440, 2040: 220, 2050: 80}),
            ("Net zero 2045", {2030: 420, 2040: 150, 2045: 0, 2050: 0}),
        ],
    )
    poland = _pathways(
        "Poland",
        rng,
        {
            1990: 470,
            1993: 400,
            2000: 390,
            2007: 410,
            2015: 380,
            2019: 380,
            2020: 350,
            2022: 365,
            2024: 330,
        },
        [
            ("Current policies", {2030: 310, 2040: 285, 2050: 260}),
            ("Energy policy 2040", {2030: 290, 2040: 220, 2050: 170}),
            ("Fit for 55 path", {2030: 260, 2040: 170, 2050: 100}),
        ],
    )
    turkiye = _pathways(
        "Türkiye",
        rng,
        {1990: 220, 2000: 300, 2010: 400, 2017: 530, 2020: 520, 2024: 590},
        [
            ("Reference", {2030: 680, 2040: 750, 2050: 800}),
            ("NDC: peak by 2030", {2030: 700, 2040: 580, 2050: 450}),
            ("Net zero 2053", {2030: 640, 2040: 380, 2050: 80}),
        ],
    )
    return _row(
        "fig-emission-pathways",
        "A region's emissions to date and its projections: grey history to a "
        "dot at the last data year, dashed projections named at their ends "
        "over the shaded right half.",
        [
            _drawn(
                "Germany: a steady decline",
                "The intended shape: history falls from the 1990 level line to "
                "the 2024 dot, three projections fan out from it, one hitting "
                "the floor in 2045. 2024 sits at 57 % of a 1990-2050 axis.",
                "emission_pathways",
                germany,
            ),
            _drawn(
                "Poland: a transition drop then a plateau",
                "An early drop and thirty flat years: the 1990 level line "
                "sits well above the plateau and the projections leave a "
                "narrow fan.",
                "emission_pathways",
                poland,
            ),
            _drawn(
                "Türkiye: still rising",
                "History ends above its 1990 level and the projections "
                "disagree on the direction; the axis takes its ceiling from "
                "the highest projection.",
                "emission_pathways",
                turkiye,
            ),
        ],
    )


def _prices(
    rng: random.Random,
    hours: int,
    *,
    zero: float,
    plateau: tuple[float, float],
    spike: float,
    spike_max: float,
    negative: float = 0.0,
) -> list[float]:
    """A year of marginal prices with the given hour shares: negative,
    zero (renewables setting the price), scarcity spikes, else the
    fuel-set plateau."""
    out: list[float] = []
    for _ in range(hours):
        draw = rng.random()
        if draw < negative:
            out.append(round(rng.uniform(-60, 0), 2))
        elif draw < negative + zero:
            out.append(0.0)
        elif draw < negative + zero + spike:
            out.append(round(rng.uniform(plateau[1], spike_max), 2))
        else:
            out.append(round(rng.uniform(*plateau), 2))
    return out


def _duration_curves_row() -> dict[str, Any]:
    rng = random.Random(_SEED + 2)  # noqa: S311 deterministic fixture data, not security
    year = 8760
    one = {
        "series": [
            {
                "name": "DE",
                "data": _prices(
                    rng, year, zero=0.3, plateau=(35, 80), spike=0.03, spike_max=400
                ),
            }
        ]
    }
    scenarios = {
        "series": [
            {
                "name": "base",
                "data": _prices(
                    rng, year, zero=0.25, plateau=(40, 85), spike=0.03, spike_max=350
                ),
            },
            {
                "name": "high_gas",
                "data": _prices(
                    rng, year, zero=0.2, plateau=(70, 140), spike=0.04, spike_max=500
                ),
            },
            {
                "name": "co2_90",
                "data": _prices(
                    rng, year, zero=0.45, plateau=(20, 60), spike=0.06, spike_max=800
                ),
            },
            {
                "name": "coal_baseload",
                "data": _prices(
                    rng, year, zero=0.02, plateau=(45, 55), spike=0.005, spike_max=120
                ),
            },
        ]
    }
    countries: dict[str, Any] = {"series": []}
    for country in _COUNTRIES:
        low = rng.uniform(20, 60)
        countries["series"].append(
            {
                "name": country,
                "data": _prices(
                    rng,
                    year,
                    zero=rng.uniform(0.05, 0.45),
                    plateau=(low, low + rng.uniform(20, 60)),
                    spike=rng.uniform(0.01, 0.05),
                    spike_max=rng.uniform(200, 600),
                ),
            }
        )
    negative = {
        "series": [
            {
                "name": "DE",
                "data": _prices(
                    rng,
                    year,
                    zero=0.2,
                    plateau=(30, 80),
                    spike=0.02,
                    spike_max=300,
                    negative=0.08,
                ),
            },
            {
                "name": "DK",
                "data": _prices(
                    rng,
                    year,
                    zero=0.25,
                    plateau=(25, 70),
                    spike=0.015,
                    spike_max=250,
                    negative=0.15,
                ),
            },
        ]
    }
    return _row(
        "fig-duration-curves",
        "Marginal prices sorted high to low over the share of hours, one line "
        "per bus or scenario: the template sorts and resamples each series to "
        "a shared grid, so a year costs a few hundred rows.",
        [
            _drawn(
                "One bus",
                "The intended shape: a short scarcity spike, a long gas plateau "
                "and a third of the year at zero. No legend for one series.",
                "duration_curves",
                one,
            ),
            _drawn(
                "Four scenarios, one bus",
                "Four shapes on one axis: a higher plateau, more zero hours "
                "with taller spikes, and a nearly flat baseload year.",
                "duration_curves",
                scenarios,
            ),
            _drawn(
                "Thirty country buses",
                "Past eight series the palette cycles and the lines thin; the "
                "legend wraps below and hover singles one out.",
                "duration_curves",
                countries,
            ),
            _drawn(
                "Negative prices",
                "Two buses dipping below zero: the axis straddles zero with a "
                "dotted zero line and the x axis stays at the bottom.",
                "duration_curves",
                negative,
            ),
        ],
    )


def _hourly(start: str, hours: int) -> list[str]:
    stamps = pd.date_range(start, periods=hours, freq="h")
    return [t.strftime("%Y-%m-%dT%H:%M") for t in stamps]


def _week_prices(
    rng: random.Random,
    *,
    level: float = 55,
    amplitude: float = 25,
    weekend: float = 0.7,
    noise: float = 5,
) -> list[float]:
    """An hourly week of prices: a morning and an evening peak, a solar dip
    at midday, quieter weekend days, some noise."""
    out: list[float] = []
    for hour in range(7 * 24):
        day, hod = divmod(hour, 24)
        shape = (
            math.exp(-(((hod - 8) / 2.5) ** 2))
            + 1.2 * math.exp(-(((hod - 19) / 2.5) ** 2))
            - 0.5 * math.exp(-(((hod - 13) / 3) ** 2))
        )
        scale = weekend if day >= 5 else 1.0  # noqa: PLR2004
        out.append(round(level * scale + amplitude * shape + rng.gauss(0, noise), 2))
    return out


def _daily_year(rng: random.Random) -> dict[str, Any]:
    """Daily means of a year with the daily minimum and maximum: winter high,
    the summer midday depressed by solar, the range wider in winter."""
    days = pd.date_range("2013-01-01", periods=365, freq="D")
    mean: list[float] = []
    low: list[float] = []
    high: list[float] = []
    for d in range(365):
        season = math.cos(2 * math.pi * (d - 15) / 365)
        m = 60 + 25 * season + rng.gauss(0, 4)
        spread = 18 + 14 * season
        mean.append(round(m, 2))
        low.append(round(m - spread * rng.uniform(0.6, 1.2), 2))
        high.append(round(m + spread * rng.uniform(0.6, 1.4), 2))
    return {
        "snapshots": [t.strftime("%Y-%m-%d") for t in days],
        "series": [{"name": "DE", "data": mean}],
        "bands": {"DE": {"low": low, "high": high}},
    }


def _time_series_row() -> dict[str, Any]:
    rng = random.Random(_SEED + 3)  # noqa: S311 deterministic fixture data, not security
    week = _hourly(_WEEK_START, 7 * 24)
    one = {"snapshots": week, "series": [{"name": "DE", "data": _week_prices(rng)}]}
    scenarios = {
        "snapshots": week,
        "series": [
            {"name": "base", "data": _week_prices(rng)},
            {"name": "high_gas", "data": _week_prices(rng, level=90, amplitude=35)},
            {"name": "co2_90", "data": _week_prices(rng, level=35, amplitude=45)},
        ],
    }
    spike = _week_prices(rng)
    for hour in range(3 * 24 + 17, 3 * 24 + 21):  # Thursday evening
        spike[hour] = round(rng.uniform(300, 420), 2)
    for hour in range(6 * 24 + 11, 6 * 24 + 15):  # Sunday midday
        spike[hour] = round(rng.uniform(-35, -5), 2)
    scarcity = {"snapshots": week, "series": [{"name": "DE", "data": spike}]}
    # Gas withdrawal by use in two networks: the network is the line style,
    # the use the colour chosen for it (heat warm, industry slate, power
    # blue), and the MW values climb to GW on the way in.
    uses = (
        ("Heat", 180, 90, "#c0392b"),
        ("Industry", 60, 8, "#4b5563"),
        ("Power", 25, 15, "#1d4ed8"),
    )
    by_use = {
        "snapshots": week,
        "unit": "MW",
        "series": [
            {
                "name": use,
                "variant": variant,
                "colour": colour,
                "data": [
                    round(max(v, 0.0) * 1000 * scale, 1)
                    for v in _week_prices(rng, level=level, amplitude=amplitude)
                ],
            }
            for use, level, amplitude, colour in uses
            for variant, scale in (("today", 1.0), ("500", 0.55))
        ],
    }
    crowd = {
        "snapshots": week,
        "unit": "MW",
        "series": [
            {"name": name, "data": _week_prices(rng, level=20 + 5 * i)}
            for i, name in enumerate(
                ["CCGT", "OCGT", "gas boiler", "gas CHP", "SMR", "DRI", "pipeline"]
            )
        ],
    }
    return _row(
        "fig-time-series",
        "Marginal prices over time, one line per bus or scenario: an hourly "
        "week as it comes, or a year resampled to daily means with the daily "
        "range as a band. Six lines at most; a comparison of networks by "
        "line style.",
        [
            _drawn(
                "Three uses in two networks, by line style",
                "Gas withdrawal by use: colour is the use, chosen for its "
                "meaning, the dashed line the second network, and the MW "
                "values were scaled to GW.",
                "time_series",
                by_use,
            ),
            _drawn(
                "Seven lines, refused",
                "The seventh line is over the cap: the refusal names the six "
                "and carries the line chart's guidance.",
                "time_series",
                crowd,
            ),
            _drawn(
                "One bus, one hourly week",
                "The intended shape: morning and evening peaks, a midday dip, "
                "a quieter weekend. Wheel to zoom, no slider for a week.",
                "time_series",
                one,
            ),
            _drawn(
                "Three scenarios, one week",
                "Scenarios take the palette in order; the cross pointer reads "
                "all three at one hour.",
                "time_series",
                scenarios,
            ),
            _drawn(
                "A year of daily means with the daily range",
                "The resampled full year: 365 daily means, the min-max band "
                "in the series' colour, wide in winter and narrow in summer.",
                "time_series",
                _daily_year(rng),
            ),
            _drawn(
                "A scarcity spike and negative hours",
                "One evening at 400 EUR/MWh and a negative Sunday midday: the "
                "axis stretches to the spike and the zero line appears.",
                "time_series",
                scarcity,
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
        _cost_breakdown_row(),
        _cost_treemap_row(),
        _capacity_map_row(rng),
        _energy_flows_row(rng),
        _dispatch_row(rng),
        _conversion_graph_row(),
        _emission_pathways_row(),
        _duration_curves_row(),
        _time_series_row(),
        _extra_row(rng),
        _failures_row(),
    ]
