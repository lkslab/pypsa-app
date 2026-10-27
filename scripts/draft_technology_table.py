"""Draft the technology table: which family and input carrier each
technology-data row has, asked of the decision model once per version.

The families, their references and the rules from a network's carriers to
technology-data rows are written here by hand; the decision model only sorts
the ~300 rows into families and names each row's input carrier. The draft is
for review: the reviewed table is checked in as
`services/charts/technology_table.json` and read without a model.

    DATA_DIR=<data dir with a decision model> \\
        uv run python scripts/draft_technology_table.py \\
        --costs <folder with costs_2030.csv> --out data/technology-table-draft.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pandas as pd

from pypsa_app.backend.schemas.decision import ChoiceAnswer, ChoiceQuestion
from pypsa_app.backend.services.agent.jev import ask_jev
from pypsa_app.backend.tasks.short_tasks import _decision_config

BATCH = 40
REQUEST_SECONDS = 60.0
YEAR = 2030

# The trade-offs the chart compares; `output` is what every row of a family
# is priced per kW of, `reference` the row the others are measured against.
FAMILIES: dict[str, dict[str, str]] = {
    "building_heat": {
        "title": "Heat in a building",
        "output": "heat",
        "reference": "decentral gas boiler",
        "description": (
            "heat made in or at one building: decentral boilers, heat pumps, "
            "resistive heaters and solar thermal collectors"
        ),
    },
    "district_heat": {
        "title": "District heat supply",
        "output": "heat",
        "reference": "central gas boiler",
        "description": (
            "heat fed into a district heating network by heat-only plants: "
            "central boilers, large heat pumps, central resistive heaters, "
            "central solar thermal, geothermal heat sources"
        ),
    },
    "hydrogen_supply": {
        "title": "Hydrogen supply",
        "output": "hydrogen",
        "reference": "SMR",
        "description": (
            "plants that make hydrogen: electrolysers, steam methane reforming "
            "with or without capture"
        ),
    },
    "firm_power": {
        "title": "Firm electricity",
        "output": "electricity",
        "reference": "CCGT",
        "description": (
            "power plants that run when called, burning a fuel or splitting "
            "uranium: gas turbines, coal and lignite plants, nuclear, oil plants, "
            "hydrogen fuel cells"
        ),
    },
    "wind_solar": {
        "title": "Wind and solar",
        "output": "electricity",
        "reference": "onwind",
        "description": (
            "wind turbines and solar photovoltaics, whose output follows the weather"
        ),
    },
    "synthetic_fuels": {
        "title": "Synthetic fuels",
        "output": "fuel",
        "reference": "Fischer-Tropsch",
        "description": (
            "plants that make a liquid or gaseous fuel from hydrogen, CO2 or biomass: "
            "Fischer-Tropsch, methanolisation, methanation, biomass-to-liquid"
        ),
    },
}
NONE = "none"
INPUTS = (
    "gas",
    "coal",
    "lignite",
    "oil",
    "uranium",
    "solid biomass",
    "biogas",
    "electricity",
    "hydrogen",
    "heat",
    "methanol",
    NONE,
)
# The output an input-carrier suffix of a unit names (`EUR/kW_e`).
UNIT_ALIASES = {"EUR/kWhth": "EUR/kW_th"}
# A network carrier to its technology-data row, first match wins; a carrier
# that is itself a row name needs no rule. Replacements take the groups.
CARRIER_RULES: list[list[str]] = [
    [
        (
            r"^(?:residential |services )?(?:rural|urban decentral) "
            r"(air|ground) heat pump$"
        ),
        r"decentral \1-sourced heat pump",
    ],
    [r"^urban central (air|ground) heat pump$", r"central \1-sourced heat pump"],
    [
        (
            r"^(?:residential |services )?(?:rural|urban decentral) "
            r"(gas boiler|oil boiler|resistive heater|solar thermal)$"
        ),
        r"decentral \1",
    ],
    [
        r"^urban central (gas boiler|resistive heater|solar thermal)$",
        r"central \1",
    ],
    [r"^H2 Electrolysis$", "electrolysis"],
    [r"^H2 Fuel Cell$", "fuel cell"],
    [r"^offwind-(?:ac|dc)$", "offwind"],
    [r"^solar$", "solar-utility"],
    [r"^solar rooftop$", "solar-rooftop"],
    [r"^biomass to liquid$", "BtL"],
    [r"^DAC$", "direct air capture"],
]


def rows(costs: Path) -> dict[str, dict[str, tuple[float, str, str]]]:
    table = pd.read_csv(costs)
    out: dict[str, dict[str, tuple[float, str, str]]] = {}
    for r in table.itertuples(index=False):
        out.setdefault(str(r.technology), {})[str(r.parameter)] = (
            float(r.value),
            str(r.unit),
            str(getattr(r, "_5", "") or ""),
        )
    return out


def describe(name: str, params: dict[str, tuple[float, str, str]]) -> str:
    bits = [f'Technology "{name}".']
    if "investment" in params:
        v, u, d = params["investment"]
        bits.append(
            f"Investment {v:g} {u}" + (f" ({d.strip()})" if d.strip() else "") + "."
        )
    effs = [f"{k} {v[0]:g}" for k, v in params.items() if k.startswith("efficiency")]
    if effs:
        bits.append("Efficiencies: " + ", ".join(effs) + ".")
    inputs = [f"{k} {v[0]:g} {v[1]}" for k, v in params.items() if k.endswith("-input")]
    if inputs:
        bits.append("Inputs: " + ", ".join(inputs) + ".")
    others = sorted(
        set(params)
        - {"investment"}
        - {k for k in params if k.startswith("efficiency") or k.endswith("-input")}
    )
    if others:
        bits.append("Other parameters: " + ", ".join(others) + ".")
    return " ".join(bits)


def state() -> str:
    lines = [
        "Rows of PyPSA's technology-data cost table, each one technology. Sort each",
        "into the family of trade-offs it is compared in, or none, and name the one",
        "energy carrier it takes in (none for wind, solar and other weather-driven",
        "or storage technologies). Families:",
    ]
    lines += [f"- {k}: {v['description']}" for k, v in FAMILIES.items()]
    lines.append(
        f"- {NONE}: storage, networks, transport vehicles, industry processes, "
        "carbon capture, anything else"
    )
    return "\n".join(lines)


async def classify(
    table: dict[str, dict[str, tuple[float, str, str]]],
) -> tuple[dict[str, Any], float]:
    config = _decision_config()
    model = os.environ.get("JEV_MODEL")
    if model:
        config = config.model_copy(update={"model": model})
    names = sorted(table)
    questions: dict[str, ChoiceQuestion] = {}
    for i, name in enumerate(names):
        text = describe(name, table[name])
        questions[f"f{i}"] = ChoiceQuestion(
            type="choice",
            instructions=f"{text} Which family is it compared in?",
            options=[*FAMILIES, NONE],
        )
        questions[f"i{i}"] = ChoiceQuestion(
            type="choice",
            instructions=f"{text} Which energy carrier does it take in?",
            options=list(INPUTS),
        )
    keys = list(questions)
    answers: dict[str, ChoiceAnswer] = {}
    cost = 0.0
    for start in range(0, len(keys), BATCH):
        batch = {k: questions[k] for k in keys[start : start + BATCH]}
        response = await ask_jev(config, state(), batch, seconds=REQUEST_SECONDS)
        for key, answer in response.answers.items():
            if not isinstance(answer, ChoiceAnswer):
                msg = f"{key} came back as another answer type"
                raise TypeError(msg)
            answers[key] = answer
        cost += response.cost or 0.0
        done = min(start + BATCH, len(keys))
        print(f"  {done}/{len(keys)} questions", flush=True)  # noqa: T201
    out: dict[str, Any] = {}
    for i, name in enumerate(names):
        family = answers[f"f{i}"]
        carrier = answers[f"i{i}"]
        if family.choice == NONE:
            continue
        out[name] = {
            "family": family.choice,
            "input": None if carrier.choice == NONE else carrier.choice,
            "p_family": round(family.probabilities.get(family.choice, 0.0), 2),
            "p_input": round(carrier.probabilities.get(carrier.choice, 0.0), 2),
        }
    return out, cost


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--costs", type=Path, required=True, help="a folder with costs_<year>.csv"
    )
    parser.add_argument("--version", default="v0.15.0")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    table = rows(args.costs / f"costs_{YEAR}.csv")
    classified, cost = asyncio.run(classify(table))
    draft = {
        "version": args.version,
        "unit_aliases": UNIT_ALIASES,
        "families": FAMILIES,
        "carrier_rules": CARRIER_RULES,
        "rows": classified,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n")
    print(  # noqa: T201
        f"{len(classified)} of {len(table)} rows in a family, "
        f"cost ${cost:.4f} -> {args.out}"
    )


if __name__ == "__main__":
    main()
