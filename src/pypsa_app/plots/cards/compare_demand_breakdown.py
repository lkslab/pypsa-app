#!/usr/bin/env python
"""compare_demand_breakdown: annual demand per load carrier, N networks
stacked.

The comparative twin of demand_breakdown: ONE stacked bar per network,
load carriers as the segments -- the validation-time check that a bundle
changed the ask by exactly as much as it promised, across every variant
at once.

Ported from zygon's plots/compare_demand_breakdown.py onto
lib.parse_multi_args (lib.py's module docstring): no --network/--baseline,
the --networks set IS the comparison.

    python -m pypsa_app.plots.cards.compare_demand_breakdown \
        --networks NC1,NC2 --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --labels 'status quo,+30% EV' --outdir DIR
"""

from __future__ import annotations

from typing import cast

from pypsa_app.plots import lib
from pypsa_app.plots.cards import demand_breakdown

PLOT_ID = "compare_demand_breakdown"
SCHEMA = {
    "min_twh": {
        "type": float,
        "default": 0.5,
        "help": "drop demand groups below this annual TWh",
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
    sums: list[float] = []
    first_n = None
    for label, nc in zip(labels, args.paths, strict=True):
        n = lib.load_network(nc)
        first_n = first_n or n
        shown, total = demand_breakdown.demand_twh(n, p["min_twh"])
        values[label] = shown
        sums.append(total)
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)

    cols = lib.carrier_colors(first_n, sorted({c for v in values.values() for c in v}))
    title = p["title"] or f"Annual demand by carrier — {len(labels)} networks"
    fig, pfig, totals, deltas = lib.stacked_vs(
        plt, values, labels, cols, "TWh/a", title, top=p["top"], refs=p["refs"]
    )

    ref = labels[0]
    caption = (
        "Annual TWh per demand group, one stack per network; deltas "
        f"measured against '{ref}'. Totals (all groups, before the "
        f"{p['min_twh']} TWh floor): "
        + ", ".join(
            f"{lab} {s:,.1f} TWh/a" for lab, s in zip(labels, sums, strict=True)
        )
        + f". Largest changes: {lib.movers(deltas, 'TWh/a')}. "
        f"{lib.resolution_note(first_n)}."
    )
    numbers: dict[str, object] = {
        "unit": "TWh/a",
        "labels": labels,
        "demand_twh": {
            lab: {c: round(v, 2) for c, v in d.items()} for lab, d in values.items()
        },
        "total_twh": {lab: round(s, 2) for lab, s in zip(labels, sums, strict=True)},
        "shown_total_twh": {
            lab: round(t, 2) for lab, t in zip(labels, totals, strict=True)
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
