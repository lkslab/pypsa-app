"""Generate the client's static carrier style table from pypsa-eur's plotting config.

pypsa-eur bakes `plotting.nice_names` and `plotting.tech_colors` onto every
network it solves (`n.carriers.nice_name` / `.color`), and the client reads
those from a focused network. A chat without a focused network, the Figures
gallery and the assumptions chart (whose technology-data names are not
carriers) have no network to read from, so this table is their fallback:
the same names and colours, keyed by carrier id and technology-data name,
plus the app-level flow names the templates use.

    uv run python scripts/gen_carrier_style.py pypsa-eur

writes `frontend/app/src/lib/registry/pypsa-eur-style.json`. Run it after a
pypsa-eur plotting config change and commit the output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

OUTPUT = (
    Path(__file__).resolve().parent.parent
    / "frontend"
    / "app"
    / "src"
    / "lib"
    / "registry"
    / "pypsa-eur-style.json"
)

# matplotlib single-letter colours pypsa-eur still uses in places.
_MATPLOTLIB_LETTERS = {
    "k": "#000000",
    "w": "#ffffff",
    "r": "#ff0000",
    "g": "#008000",
    "b": "#0000ff",
    "c": "#00bfbf",
    "m": "#bf00bf",
    "y": "#bfbf00",
}

# Names pypsa-eur's `nice_names` does not carry, mostly technology-data rows
# the assumptions chart shows and the flow names the figure templates emit.
# A colour given here wins over `tech_colors`; None keeps the config's.
EXTRAS: dict[str, tuple[str, str | None]] = {
    "offwind": ("Offshore Wind", None),
    "decentral air-sourced heat pump": ("Air heat pump (buildings)", "#36eb41"),
    "central air-sourced heat pump": ("Air heat pump (district)", "#36eb41"),
    "decentral ground-sourced heat pump": ("Ground heat pump", "#2fb537"),
    "decentral resistive heater": ("Resistive heater", "#d8f9b8"),
    "decentral gas boiler": ("Gas boiler", "#db6a25"),
    "gas boiler steam": ("Gas steam boiler", "#853403"),
    "solid biomass boiler steam": ("Biomass steam boiler", "#7a6d26"),
    "electric boiler steam": ("Electric steam boiler", "#2d2a66"),
    "industrial heat pump high temperature": ("Industrial heat pump", "#2fb537"),
    "direct firing gas": ("Gas direct firing", "#853403"),
    "direct firing solid fuels": ("Solid fuel direct firing", "#7a6d26"),
    "central water tank storage": ("Water tank (district heat)", "#e69487"),
    "decentral water tank storage": ("Water tank (building)", "#e69487"),
    "Fischer-Tropsch": ("Fischer-Tropsch", "#25c49a"),
    "electrobiofuels": ("Electrobiofuels", "red"),
    "BtL": ("Biomass-to-liquid", "#32CD32"),
    "methanolisation": ("Methanolisation", "#83d6d5"),
    "solid biomass": ("Solid biomass", "#baa741"),
    "biogas": ("Biogas", "#e3d37d"),
    "solar-hsat": ("Solar (tracking)", None),
    "solar-utility": ("Solar (utility)", "#f9d002"),
    "solar-utility single-axis tracking": ("Solar (utility, tracking)", "#fdb915"),
    "solar-rooftop": ("Solar (rooftop)", "#ffea80"),
    "nuclear": ("Nuclear", None),
    "coal": ("Coal", None),
    "lignite": ("Lignite", None),
    "biomass": ("Biomass", None),
    "geothermal": ("Geothermal", None),
    "gas": ("Gas", None),
    "oil": ("Oil", None),
    "battery inverter": ("Battery inverter", "#88a75b"),
    "battery storage": ("Battery storage", "#ace37f"),
    "battery charger": ("Battery charging", None),
    "battery discharger": ("Battery discharging", None),
    "battery charging": ("Battery charging", "#88a75b"),
    "battery discharging": ("Battery discharging", "#ace37f"),
    "electrolysis": ("Electrolysis", "#ff29d9"),
    "fuel cell": ("Fuel cell", "#c251ae"),
    "hydrogen storage underground": ("H2 storage (underground)", "#bf13a0"),
    "hydrogen storage tank type 1": ("H2 storage (tank)", "#bf13a0"),
    "H2 charging": ("H2 charging", "#ff29d9"),
    "H2 discharging": ("H2 discharging", "#c251ae"),
    "PHS charging": ("Pumped hydro charging", "#51dbcc"),
    "PHS discharging": ("Pumped hydro discharging", "#51dbcc"),
    "load": ("Electricity demand", "#110d63"),
    "electricity demand": ("Electricity demand", "#110d63"),
    "demand": ("Demand", "#110d63"),
    "exports": ("Exports", "#8a1caf"),
    "imports": ("Imports", "#70af1d"),
    "losses": ("Losses", "#9a9a9a"),
    "curtailment": ("Curtailment", "#d0d0d0"),
    "load shedding": ("Load shedding", "#dd2e23"),
    "AC": ("AC", None),
    "DC": ("DC", None),
}


def _prettify(name: str) -> str:
    """A display name for a key `nice_names` does not cover: first letter up."""
    return name[:1].upper() + name[1:]


def _color(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return _MATPLOTLIB_LETTERS.get(value, value)


def build(plotting: dict[str, Any]) -> dict[str, dict[str, str]]:
    nice_names: dict[str, str] = dict(plotting.get("nice_names") or {})
    tech_colors: dict[str, Any] = dict(plotting.get("tech_colors") or {})
    table: dict[str, dict[str, str]] = {}
    for key, raw in tech_colors.items():
        color = _color(raw)
        if color is None:
            continue
        table[str(key)] = {
            "niceName": nice_names.get(key, _prettify(str(key))),
            "color": color,
        }
    for key, nice in nice_names.items():
        if key in table:
            table[key]["niceName"] = nice
    for key, (nice, color) in EXTRAS.items():
        current = table.get(key, {})
        resolved = color or current.get("color")
        if resolved is None:
            continue
        table[key] = {"niceName": nice, "color": resolved}
    return dict(sorted(table.items()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="a pypsa-eur checkout")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    config = yaml.safe_load(
        (args.checkout / "config" / "plotting.default.yaml").read_text()
    )
    table = build(config.get("plotting") or {})
    args.output.write_text(json.dumps(table, indent=2) + "\n")
    print(f"{len(table)} entries -> {args.output}")  # noqa: T201 script output


if __name__ == "__main__":
    main()
