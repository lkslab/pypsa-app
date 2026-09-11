#!/usr/bin/env python
"""compare_energy_balance: supply vs withdrawal at a bus carrier, N
networks.

The comparative twin of energy_balance: ONE stacked bar per network at
the chosen bus carrier, supply stacked up from zero and withdrawal down,
so who replaced whom is read across the set in one panel. The headline
number over each bar is the supply side (the stack sums to ~0 by
construction).

Ported from zygon's plots/compare_energy_balance.py onto
lib.parse_multi_args (lib.py's module docstring): no --network/--reference,
the --networks set IS the comparison.

    python -m pypsa_app.plots.cards.compare_energy_balance \
        --networks NC1,NC2 --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --labels 'status quo,coal-free' \
        --params '{"bus_carrier": "AC"}' --outdir DIR
"""

from __future__ import annotations

from typing import cast

from pypsa_app.plots import lib
from pypsa_app.plots.cards import energy_balance

PLOT_ID = "compare_energy_balance"
SCHEMA = {
    "bus_carrier": {
        "type": str,
        "default": "AC",
        "help": "bus carrier to balance (AC, low voltage, H2, gas, ... -- "
        "whatever the networks declare)",
    },
    "min_twh": {
        "type": float,
        "default": 0.05,
        "help": "drop entries below this |TWh/a|",
    },
    "top": {
        "type": int,
        "default": 12,
        "help": "carriers to stack; the rest fold into 'other'",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("TWh/a", "network"),
}


def main() -> None:
    args = lib.parse_multi_args(PLOT_ID, SCHEMA)
    p, labels = args.p, args.labels
    p["refs"] = lib.check_refs(p["refs"], PLOT_ID, "network")
    plt = lib.style()

    values: dict[str, dict[str, float]] = {}
    supplies: list[float] = []
    first_n = None
    for label, nc in zip(labels, args.paths, strict=True):
        n = lib.load_network(nc)
        first_n = first_n or n
        if p["bus_carrier"] not in set(n.buses.carrier):
            msg = (
                f"error: bus_carrier '{p['bus_carrier']}' not in network "
                f"'{label}'. Present: {sorted(set(n.buses.carrier))}"
            )
            raise SystemExit(msg)
        bal = energy_balance.balance(n, p["bus_carrier"])
        values[label] = {c: v for c, v in bal.items() if abs(v) >= p["min_twh"]}
        supplies.append(sum(v for v in bal.values() if v > 0))
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)

    cols = lib.carrier_colors(first_n, sorted({c for v in values.values() for c in v}))
    title = p["title"] or (
        f"Energy balance at '{p['bus_carrier']}' — {len(labels)} networks"
    )
    fig, pfig, _totals, deltas = lib.stacked_vs(
        plt,
        values,
        labels,
        cols,
        "TWh/a  (+ supply / − withdrawal)",  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
        title,
        top=p["top"],
        totals=supplies,
        refs=p["refs"],
    )

    ref = labels[0]
    caption = (
        f"Supply above the zero line, withdrawal below, at '{p['bus_carrier']}' "
        "buses; storage and transmission appear on both sides. Labels over "
        f"the bars are supply; deltas measured against '{ref}'. Largest "
        f"changes: {lib.movers(deltas, 'TWh/a')}. {lib.resolution_note(first_n)}."
    )
    numbers: dict[str, object] = {
        "unit": "TWh/a",
        "labels": labels,
        "balance_twh": {
            lab: {c: round(v, 3) for c, v in d.items()} for lab, d in values.items()
        },
        "supply_twh": {
            lab: round(s, 2) for lab, s in zip(labels, supplies, strict=True)
        },
        "delta_vs_reference": deltas,
    }
    if p["refs"]:
        numbers["references"] = p["refs"]
    source = cast(
        "lib.Source", {"networks": args.sources, "labels": labels, "reference": ref}
    )
    lib.finish(args.outdir, PLOT_ID, p, source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
