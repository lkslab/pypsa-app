#!/usr/bin/env python
"""compare_emissions: CO2 by carrier vs cap, N networks stacked.

The comparative twin of emissions: ONE stacked bar per network, emitting
carriers as the segments, each network's own CO2 cap drawn across its bar
as a reference-colored tick, so "did the constraint bind, and who paid
for it" reads across the whole set. Sector-coupled networks are read off
the co2 bus, power-only networks from generator dispatch (per network,
recorded in meta).

Ported from zygon's plots/compare_emissions.py onto lib.parse_multi_args
(lib.py's module docstring): no --network/--reference, the --networks set
IS the comparison.

    python -m pypsa_app.plots.cards.compare_emissions \
        --networks NC1,NC2 --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --labels 'status quo,-55% target' --outdir DIR
"""

from __future__ import annotations

from typing import cast

from pypsa_app.plots import lib
from pypsa_app.plots.cards import emissions

PLOT_ID = "compare_emissions"
SCHEMA = {
    "min_mt": {
        "type": float,
        "default": 0.01,
        "help": "drop carriers below this MtCO2/a",
    },
    "top": {
        "type": int,
        "default": 12,
        "help": "carriers to stack; the rest fold into 'other'",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("MtCO2/a", "network"),
}
# mirrors emissions.py's binding thresholds (private there): a shadow price
# above this reads as binding, so does emitted within this cap fraction
_BINDING_MU_EUR_T = 0.5
_BINDING_CAP_FRACTION = 0.98


def main() -> None:
    args = lib.parse_multi_args(PLOT_ID, SCHEMA)
    p, labels = args.p, args.labels
    p["refs"] = lib.check_refs(p["refs"], PLOT_ID, "network")
    plt = lib.style()

    values: dict[str, dict[str, float]] = {}
    methods: dict[str, str] = {}
    caps: list[float | None] = []
    prices: dict[str, float] = {}
    first_n = None
    for label, nc in zip(labels, args.paths, strict=True):
        n = lib.load_network(nc)
        first_n = first_n or n
        by_carrier, method = emissions.by_carrier_mt(n)
        methods[label] = method
        values[label] = {c: v for c, v in by_carrier.items() if v >= p["min_mt"]}
        cap, mu = emissions.co2_constraint(n)
        caps.append(cap / 1e6 if cap is not None else None)
        if mu is not None:
            prices[label] = round(mu, 2)
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)

    cols = lib.carrier_colors(first_n, sorted({c for v in values.values() for c in v}))
    title = p["title"] or f"CO2 emitted by carrier — {len(labels)} networks"
    fig, pfig, totals, deltas = lib.stacked_vs(
        plt,
        values,
        labels,
        cols,
        "MtCO2/a",
        title,
        fmt="{:,.2f}",
        top=p["top"],
        marks=caps,
        mark_label="cap",
        refs=p["refs"],
    )

    ref = labels[0]
    emitted = {lab: round(t, 4) for lab, t in zip(labels, totals, strict=True)}
    binding = {
        lab: bool(
            (prices.get(lab) is not None and abs(prices[lab]) > _BINDING_MU_EUR_T)
            or (
                cap is not None
                and cap > 0
                and emitted[lab] >= _BINDING_CAP_FRACTION * cap
            )
        )
        for lab, cap in zip(labels, caps, strict=True)
    }
    caption = (
        "MtCO2/a per carrier, one stack per network; ticks are each "
        "network's own cap. Emitted: "
        + ", ".join(
            f"{lab} {emitted[lab]:,.2f} Mt" + (" (cap binding)" if binding[lab] else "")
            for lab in labels
        )
        + f". Deltas measured against '{ref}'; largest changes: "
        f"{lib.movers(deltas, 'Mt', fmt='{:+,.2f}')}. Cap units follow each "
        "network's constraint (weekly-window runs carry week-scaled caps). "
        f"{lib.resolution_note(first_n)}."
    )
    numbers: dict[str, object] = {
        "unit": "MtCO2/a",
        "labels": labels,
        "by_carrier_mt": {
            lab: {c: round(v, 4) for c, v in d.items()} for lab, d in values.items()
        },
        "emitted_mt": emitted,
        "cap_mt": dict(zip(labels, caps, strict=True)),
        "shadow_price_eur_t": prices,
        "binding": binding,
        "method": methods,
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
