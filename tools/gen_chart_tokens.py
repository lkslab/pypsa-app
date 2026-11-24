"""Rebuild the `carriers` block of `chart-tokens.json` from a pypsa-eur checkout.

    python -m tools.gen_chart_tokens workflows/pypsa-eur

Reads `config/plotting.default.yaml`, overlays `EXTRAS`, and rewrites
`carriers` and `provenance`. Other keys are kept.
"""

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parent.parent
TOKENS = ROOT / "frontend" / "app" / "src" / "lib" / "registry" / "chart-tokens.json"
SOURCE = (
    "pypsa-eur config/plotting.default.yaml (tech_colors, nice_names) "
    "at the pypsa-eur profile's pinned_ref"
)

HEX = re.compile(r"#[0-9a-fA-F]{6}")

# matplotlib single-letter colours pypsa-eur still uses in places.
MATPLOTLIB_LETTERS = {
    "b": "#0000ff",
    "g": "#008000",
    "r": "#ff0000",
    "c": "#00bfbf",
    "m": "#bf00bf",
    "y": "#bfbf00",
    "k": "#000000",
    "w": "#ffffff",
}

# Names `nice_names` lacks. A colour here wins over `tech_colors`, None keeps it.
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
    "electrobiofuels": ("Electrobiofuels", "#ff0000"),
    "BtL": ("Biomass-to-liquid", "#32cd32"),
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


def _color(value: Any) -> str:
    """`value` as `#rrggbb`, after the matplotlib letter map; anything else raises."""
    text = value.strip() if isinstance(value, str) else value
    color = MATPLOTLIB_LETTERS.get(text, text)
    if not isinstance(color, str) or not HEX.fullmatch(color):
        msg = f"not a #rrggbb colour: {value!r}"
        raise ValueError(msg)
    return color.lower()


def build_carriers(checkout: Path) -> dict[str, dict[str, str]]:
    """The carrier table of a pypsa-eur checkout, sorted by key."""
    path = checkout / "config" / "plotting.default.yaml"
    plotting = yaml.safe_load(path.read_text())["plotting"]
    nice_names: dict[str, str] = plotting["nice_names"]
    table: dict[str, dict[str, str]] = {}
    for key, raw in plotting["tech_colors"].items():
        name = str(key)
        # an EXTRAS colour replaces the upstream one, which may be a CSS name
        replaced = EXTRAS.get(name, ("", None))[1] is not None
        table[name] = {
            "niceName": nice_names.get(key) or name[:1].upper() + name[1:],
            "color": "" if replaced else _color(raw),
        }
    for key, (nice, raw) in EXTRAS.items():
        color = _color(raw) if raw is not None else table[key]["color"]
        table[key] = {"niceName": nice, "color": color}
    return dict(sorted(table.items()))


def _git(checkout: Path, fmt: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(checkout), "log", "-1", f"--format={fmt}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def write_tokens(checkout: Path, out: Path) -> None:
    """Rewrite `provenance` and `carriers` of `out`, spliced as text."""
    text = out.read_text()
    rest = text[text.index('\n  "light":') :]
    head = {
        "provenance": {
            "source": SOURCE,
            "commit": _git(checkout, "%H"),
            "date": _git(checkout, "%cs"),
        },
        "carriers": build_carriers(checkout),
    }
    body = json.dumps(head, indent=2, ensure_ascii=False)
    spliced = body.removesuffix("\n}") + "," + rest
    if list(json.loads(spliced)) != list(json.loads(text)):
        msg = f"splicing changed the top-level keys of {out}"
        raise ValueError(msg)
    out.write_text(spliced)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="a pypsa-eur checkout")
    parser.add_argument("--out", type=Path, default=TOKENS)
    args = parser.parse_args()
    write_tokens(args.checkout, args.out)


if __name__ == "__main__":
    main()
