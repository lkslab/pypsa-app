#!/usr/bin/env python
"""marginal_prices: time-averaged shadow prices per bus carrier.

Results card: what energy costs at the margin in this solve. One bar per
bus carrier: the snapshot-weighted mean of the carrier's nodal prices,
buses within a carrier weighted EQUALLY -- not by demand, so a small bus
counts like a large one. The scarcity signature (how the extreme hours
look) is its own card: price_duration.

Ported from zygon's plots/marginal_prices.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.marginal_prices --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from pypsa_app.plots import lib

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "marginal_prices"
SCHEMA = {
    "max_carriers": {"type": int, "default": 8, "help": "bus carriers to show"},
    "title": {"type": str, "default": "", "help": "figure title override"},
}


def mean_prices(net: pypsa.Network) -> dict[str, float]:
    """Snapshot-weighted mean marginal price per bus carrier; buses within
    a carrier enter unweighted."""
    mp = net.buses_t.marginal_price
    if mp.empty:
        sys.exit(
            "error: no marginal prices in this network (not solved, or duals not saved)"
        )
    w = net.snapshot_weightings.objective
    out: dict[str, float] = {}
    for carrier in net.buses.carrier.unique():
        buses = [
            b for b in net.buses.index[net.buses.carrier == carrier] if b in mp.columns
        ]
        if buses:
            prices = mp[buses].mean(axis=1)
            out[carrier] = float((prices * w).sum() / w.sum())
    return out


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    means = dict(
        sorted(mean_prices(n).items(), key=lambda kv: -abs(kv[1]))[: p["max_carriers"]]
    )
    ref_means = mean_prices(ref) if ref is not None else None
    shown_ref = (
        {c: ref_means.get(c, 0.0) for c in means} if ref_means is not None else None
    )

    fig, pfig, _deltas = lib.barh_vs(
        plt,
        means,
        shown_ref,
        lib.carrier_colors(n, means),
        "time-averaged marginal price (EUR/MWh)",
        p["title"] or "Marginal prices -- mean by bus carrier",
    )

    ac = means.get("AC")
    caption = (
        (f"Mean electricity price {ac:,.1f} EUR/MWh. " if ac is not None else "")
        + "Snapshot-weighted time averages; buses within a carrier weighted "
        "equally, not by demand. Scarcity hours live in price_duration. "
        f"{lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "mean_price_eur_mwh": {k: round(v, 2) for k, v in means.items()}
    }
    if ref_means is not None:
        numbers["baseline_mean_price_eur_mwh"] = {
            k: round(v, 2) for k, v in ref_means.items()
        }

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
