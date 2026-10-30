"""A chart's default title, derived from its definition."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.charts.technology_table import (
    BASELINE_FAMILY,
    technology_table,
)

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartDefinition

_SUFFIX = {"duration_curve": "duration curve", "heatmap": "heatmap"}
_HEADS = {
    ("dispatch", "storage"): "storage dispatch and state of charge",
    ("dispatch", "generator"): "generator dispatch",
}
_LAYERS = {
    "co2_storage": "CO2 storage sites",
    "salt_caverns": "Salt caverns",
    "capacity_factor": "Capacity factor, {tech}",
    "land_availability": "Land open to {tech}",
    "power_plants": "Existing power plants",
    "grid": "The grid the model starts from",
    "plants_on_grid": "Plants on the grid",
    "potential": "Potential by region, {tech}",
    "built_up": "Built-up land",
    "land_cover": "Land cover and {tech}",
    "cell_capacity_factor": "Capacity factor per weather cell, {tech}",
    "existing_plants": "Existing power plants",
    "existing_grid": "The transmission grid today",
    "industry_sites": "Industrial sites and their emissions",
    "dh_areas": "District heating areas",
    "geothermal_temperature": "Rock temperature at {depth} km",
}
TECH_NAMES = {
    "onwind": "onshore wind",
    "offwind": "offshore wind",
    "offwind-ac": "offshore wind, fixed (AC)",
    "offwind-dc": "offshore wind, fixed (DC)",
    "offwind-float": "floating offshore wind",
    "solar": "solar",
    "solar-hsat": "tracking solar",
}


def _words(value: str) -> str:
    return value.replace("_", " ")


def default_title(definition: ChartDefinition) -> str:  # noqa: PLR0911 - a return per source
    """`"Optimal capacity"`, `"Prices duration curve"`: what the chart shows."""
    layer = definition.query.get("layer")
    if definition.source == "resource_map" and layer in _LAYERS:
        tech = str(definition.query.get("tech") or "onwind")
        if layer == "capacity_factor" and definition.query.get("by") == "region":
            return f"Capacity factor by region, {TECH_NAMES.get(tech, tech)}"
        return _LAYERS[str(layer)].format(
            tech=TECH_NAMES.get(tech, tech),
            depth=definition.query.get("depth_km") or 3,
        )
    if definition.source == "plant_fleet":
        return "Existing capacity by fuel"
    if definition.source == "emission_history":
        gas = definition.query.get("gas")
        return (
            "CO2 emissions since 1990"
            if gas == "co2"
            else ("Greenhouse gas emissions since 1990")
        )
    if definition.source in ("technology_costs", "technology_assumptions"):
        family = definition.query.get("family")
        if family is None and definition.source == "technology_assumptions":
            family = BASELINE_FAMILY
        if not family:
            return "Technology costs"
        known = technology_table().families.get(str(family))
        return f"Technology costs: {known.title if known else _words(str(family))}"
    if definition.source == "energy_balance":
        return (
            "Final energy use by country"
            if definition.query.get("by") == "country"
            else "Final energy use by sector"
        )
    if definition.source == "industry_heat":
        return "Industrial heat demand by temperature band" + (
            ", by country" if definition.query.get("by") == "country" else ""
        )
    subject = definition.query.get("metric") or definition.query.get("attribute")
    head = _words(str(subject)) if subject else _words(definition.source)
    if (definition.source, definition.form) in _HEADS:
        head = _HEADS[definition.source, definition.form]
        carrier = definition.query.get("carrier")
        if carrier:
            head = f"{head} of {carrier}"
    suffix = _SUFFIX.get(definition.form)
    text = f"{head} {suffix}" if suffix else head
    if definition.facet:
        text = f"{text} by {_words(definition.facet)}"
    return text[:1].upper() + text[1:]
