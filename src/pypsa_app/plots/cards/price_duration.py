#!/usr/bin/env python
"""price_duration: price duration curves, the scarcity signature.

Results card: a bus carrier's nodal price, averaged across the carrier's
buses per snapshot, sorted descending over the share of hours. The head
of the curve is the scarcity hours, the tail the surplus (zero/negative-
price) hours. A flat curve means no scarcity at this resolution. Mean
price per carrier is its own card: marginal_prices.

Ported from zygon's plots/price_duration.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.price_duration --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import numpy as np

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import numpy.typing as npt
    import pypsa

PLOT_ID = "price_duration"
SCHEMA = {
    "carriers": {
        "type": str,
        "default": "AC,H2",
        "help": "comma-separated bus carriers to draw; a carrier absent "
        "from the network is skipped",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}
STYLES = {"AC": "-", "H2": "--"}
# regime shares: 0.1 clears the noisy_costs jitter, "ceiling" is within 1%
# of the curve's own max (= VOLL when shedding binds)
_ZERO_PRICE_EUR_MWH = 0.1
_CEILING_FRACTION = 0.99


def duration(net: pypsa.Network, carrier: str) -> npt.NDArray[np.float64] | None:
    mp = net.buses_t.marginal_price
    buses = [
        b for b in net.buses.index[net.buses.carrier == carrier] if b in mp.columns
    ]
    return np.sort(mp[buses].mean(axis=1).to_numpy())[::-1] if buses else None


def color_for(carrier: str) -> str:
    if carrier == "AC":
        return house_style.BASES["elec"]
    if carrier == "H2":
        return house_style.BASES["h2"]
    return house_style.color_for(carrier)


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    if n.buses_t.marginal_price.empty:
        sys.exit(
            "error: no marginal prices in this network (not solved, or duals not saved)"
        )
    wanted = [c.strip() for c in p["carriers"].split(",") if c.strip()]

    fig, ax = plt.subplots(figsize=(7.5, 4.6))
    curves: dict[str, npt.NDArray[np.float64]] = {}
    ref_curves: dict[str, npt.NDArray[np.float64]] = {}
    for carrier in wanted:
        prices = duration(n, carrier)
        if prices is None:
            continue
        curves[carrier] = prices
        ax.plot(
            np.linspace(0, 100, len(prices)),
            prices,
            lw=1.8,
            color=color_for(carrier),
            ls=STYLES.get(carrier, "-"),
            label=house_style.label_for(carrier),
        )
        if ref is not None:
            rp = duration(ref, carrier)
            if rp is not None:
                ref_curves[carrier] = rp
                ax.plot(
                    np.linspace(0, 100, len(rp)),
                    rp,
                    lw=1.3,
                    color=house_style.THEME["reference"],
                    ls=STYLES.get(carrier, "-"),
                    label=f"{house_style.label_for(carrier)} reference",
                )
    if not curves:
        sys.exit(
            f"error: none of {wanted} present as bus carriers in this "
            "network -- pass carriers from n.buses.carrier via --params"
        )
    ax.set_xlabel("share of hours (%)")
    ax.set_ylabel("EUR/MWh")
    ax.legend(fontsize=9)
    ax.set_title(p["title"] or "Price duration curve", loc="left")

    go = lib.try_plotly()
    pfig = None
    if go:
        traces = []
        for carrier, prices in curves.items():
            traces.append(
                go.Scatter(
                    x=np.linspace(0, 100, len(prices)),
                    y=prices,
                    name=house_style.label_for(carrier),
                    line={
                        "color": color_for(carrier),
                        "width": 2,
                        "dash": "dash" if STYLES.get(carrier) == "--" else "solid",
                    },
                )
            )
        for carrier, rp in ref_curves.items():
            traces.append(
                go.Scatter(
                    x=np.linspace(0, 100, len(rp)),
                    y=rp,
                    name=f"{house_style.label_for(carrier)} reference",
                    line={
                        "color": house_style.THEME["reference"],
                        "width": 1.3,
                        "dash": "dash" if STYLES.get(carrier) == "--" else "solid",
                    },
                )
            )
        pfig = go.Figure(traces)
        pfig.update_layout(
            template="plotly_white",
            title=p["title"] or "Price duration curve",
            xaxis_title="share of hours (%)",
            yaxis_title="EUR/MWh",
        )

    lead = next(iter(curves))
    caption = (
        f"Peak {lead} price {float(curves[lead][0]):,.1f} EUR/MWh. Duration "
        "curve sorted descending -- a flat curve means no scarcity hours "
        f"at this resolution. {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "price_max_eur_mwh": {c: round(float(v[0]), 1) for c, v in curves.items()},
        "price_p95_eur_mwh": {
            c: round(float(np.percentile(v, 95)), 1) for c, v in curves.items()
        },
        "price_median_eur_mwh": {
            c: round(float(np.median(v)), 1) for c, v in curves.items()
        },
        "price_min_eur_mwh": {c: round(float(v[-1]), 1) for c, v in curves.items()},
        "zero_price_share_pct": {
            c: round(float((v < _ZERO_PRICE_EUR_MWH).mean() * 100), 1)
            for c, v in curves.items()
        },
        "ceiling_share_pct": {
            c: round(float((v >= _CEILING_FRACTION * v[0]).mean() * 100), 1)
            for c, v in curves.items()
        },
    }
    if ref is not None and ref_curves:
        numbers["reference_price_max_eur_mwh"] = {
            c: round(float(v[0]), 1) for c, v in ref_curves.items()
        }

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
