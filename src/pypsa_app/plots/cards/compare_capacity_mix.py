#!/usr/bin/env python
"""compare_capacity_mix: installed capacity by carrier, N networks stacked.

The comparative twin of capacity_mix: ONE stacked bar per network,
carriers as the segments, so total build-out and its composition are
read off the same panel. Deltas are measured against the FIRST network.

Ported from zygon's plots/compare_capacity_mix.py onto lib.parse_multi_args
(lib.py's module docstring): no --network/--reference, the --networks set
IS the comparison.

    python -m pypsa_app.plots.cards.compare_capacity_mix \
        --networks NC1,NC2 --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --labels 'status quo,coal-free 2035' --outdir DIR
"""

from __future__ import annotations

from typing import cast

from pypsa_app.plots import lib

PLOT_ID = "compare_capacity_mix"
SCHEMA = {
    "optimised": {
        "type": bool,
        "default": True,
        "help": "p_nom_opt (solved) vs p_nom (as-built)",
    },
    "top": {
        "type": int,
        "default": 12,
        "help": "carriers to stack; the rest fold into 'other'",
    },
    "sector": {
        "type": str,
        "default": "power",
        "choices": ["power", "all"],
        "help": "power = electricity buses only (sector-coupled networks "
        "model fuel supply as pseudo-generators)",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("GW", "network"),
}


def main() -> None:
    args = lib.parse_multi_args(PLOT_ID, SCHEMA)
    p, labels = args.p, args.labels
    p["refs"] = lib.check_refs(p["refs"], PLOT_ID, "network")
    plt = lib.style()

    values: dict[str, dict[str, float]] = {}
    first_n = None
    for label, nc in zip(labels, args.paths, strict=True):
        n = lib.load_network(nc)
        first_n = first_n or n
        values[label] = lib.capacity_gw(n, optimised=p["optimised"], sector=p["sector"])
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)

    cols = lib.carrier_colors(first_n, sorted({c for v in values.values() for c in v}))
    title = p["title"] or f"Installed capacity by technology — {len(labels)} networks"
    fig, pfig, totals, deltas = lib.stacked_vs(
        plt, values, labels, cols, "GW", title, top=p["top"], refs=p["refs"]
    )

    ref = labels[0]
    caption = (
        "Installed GW per carrier, one stack per network; deltas measured "
        f"against '{ref}'. Totals: "
        + ", ".join(f"{lab} {t:,.1f} GW" for lab, t in zip(labels, totals, strict=True))
        + f". Largest changes: {lib.movers(deltas, 'GW')}. "
        f"{lib.resolution_note(first_n)}."
    )
    numbers: dict[str, object] = {
        "unit": "GW",
        "labels": labels,
        "capacity_gw": values,
        "total_gw": {lab: round(t, 3) for lab, t in zip(labels, totals, strict=True)},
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
