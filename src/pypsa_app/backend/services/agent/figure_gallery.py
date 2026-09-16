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


def _assumptions_row() -> dict[str, Any]:
    five = [
        "onwind",
        "solar",
        "battery storage",
        "hydrogen storage underground",
        "OCGT",
    ]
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
        ("OCGT", "efficiency"),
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
                "The intended shape: storage investment on its own per-kWh "
                "panel, no efficiency bar for a technology without one.",
                build_assumptions_figure(tables_one, five),
            ),
            _variant(
                "Three horizons, the ten default technologies",
                "Thirty-three bars in five panels, one palette colour per "
                "horizon; the long technology names get the left margin.",
                build_assumptions_figure(tables_three, [*ten, "solar-hsat"]),
            ),
            _variant(
                "Missing rows in the cost data",
                "Rows the dataset lacks draw no bar instead of the fill value, "
                "and a panel no technology has a value for (fuel, efficiency) "
                "goes.",
                build_assumptions_figure(tables_sparse, five),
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
        _extra_row(rng),
        _failures_row(),
    ]
