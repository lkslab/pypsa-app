#!/usr/bin/env python
"""compare_system_cost: annualised capex+opex per carrier, N networks
stacked.

The comparative twin of system_cost: ONE stacked bar per network,
carriers as the segments -- what the system costs and which technology
the money moved to, in one panel. The objective of each network is
reported alongside (it excludes brownfield sunk capex, so total !=
objective by construction).

Ported from zygon's plots/compare_system_cost.py onto lib.parse_multi_args
(lib.py's module docstring): no --network/--baseline, the --networks set
IS the comparison.

    python -m pypsa_app.plots.cards.compare_system_cost \
        --networks NC1,NC2 --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --labels 'status quo,coal-free' --outdir DIR
"""

from __future__ import annotations

from typing import cast

from pypsa_app.plots import lib
from pypsa_app.plots.cards import system_cost

PLOT_ID = "compare_system_cost"
SCHEMA = {
    "top": {
        "type": int,
        "default": 12,
        "help": "carriers to stack; the rest fold into 'other'",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("bn EUR/a", "network"),
}


def main() -> None:
    args = lib.parse_multi_args(PLOT_ID, SCHEMA)
    p, labels = args.p, args.labels
    p["refs"] = lib.check_refs(p["refs"], PLOT_ID, "network")
    plt = lib.style()

    values: dict[str, dict[str, float]] = {}
    objectives: dict[str, float] = {}
    first_n = None
    for label, nc in zip(labels, args.paths, strict=True):
        n = lib.load_network(nc)
        first_n = first_n or n
        total_by, _capex, _opex = system_cost.cost_by_carrier(n)
        values[label] = total_by
        objectives[label] = round((getattr(n, "objective", 0) or 0) / 1e9, 3)
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)

    cols = lib.carrier_colors(first_n, sorted({c for v in values.values() for c in v}))
    title = p["title"] or f"System cost by carrier — {len(labels)} networks"
    fig, pfig, totals, deltas = lib.stacked_vs(
        plt,
        values,
        labels,
        cols,
        "bn EUR/a",
        title,
        fmt="{:,.2f}",
        top=p["top"],
        refs=p["refs"],
    )

    ref = labels[0]
    caption = (
        "Annualised capex+opex per carrier, one stack per network; deltas "
        f"measured against '{ref}'. Objectives: "
        + ", ".join(f"{lab} {objectives[lab]:,.2f} bn" for lab in labels)
        + " — the objective excludes brownfield sunk capex, so a gap to the "
        "stack total is expected. Largest changes: "
        f"{lib.movers(deltas, 'bn EUR/a', fmt='{:+,.2f}')}. "
        f"{lib.resolution_note(first_n)}."
    )
    numbers: dict[str, object] = {
        "unit": "bn EUR/a",
        "labels": labels,
        "cost_bn": {
            lab: {c: round(v, 3) for c, v in d.items()} for lab, d in values.items()
        },
        "total_bn": {lab: round(t, 3) for lab, t in zip(labels, totals, strict=True)},
        "objective_bn": objectives,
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
