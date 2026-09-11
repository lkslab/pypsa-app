#!/usr/bin/env python
"""price_heatmap: the temporal shape of marginal prices.

Results card: hour-of-day x month heatmap of a bus carrier's nodal price
(averaged across the carrier's buses per snapshot). The chronology the
duration curve deliberately destroys: evening ramps, seasonal scarcity,
solar-hour zero-price blocks all read directly off the grid. Statistics
live in price_duration, the mean per carrier in marginal_prices.

Ported from zygon's plots/price_heatmap.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.price_heatmap --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa
    from matplotlib.axes import Axes
    from matplotlib.collections import QuadMesh

PLOT_ID = "price_heatmap"
SCHEMA = {
    "bus_carrier": {
        "type": str,
        "default": "AC",
        "help": "which buses to price (AC = electricity; H2/heat/... on "
        "sector networks)",
    },
    "agg": {
        "type": str,
        "default": "mean",
        "choices": ["mean", "max"],
        "help": "cell aggregation over the (hour, month) group: mean = "
        "typical shape, max = worst-hour shape",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}
MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
# below this a price reads as zero (clears solver jitter), not a comparison
_ZERO_PRICE_EUR_MWH = 0.1


def carrier_series(net: pypsa.Network, carrier: str) -> pd.Series | None:
    """Per-snapshot mean nodal price of one bus carrier, or None."""
    mp = net.buses_t.marginal_price
    buses = [
        b for b in net.buses.index[net.buses.carrier == carrier] if b in mp.columns
    ]
    return mp[buses].mean(axis=1) if buses else None


def grid(series: pd.Series, agg: str) -> pd.DataFrame:
    """hour-of-day x month pivot of a snapshot-indexed price series."""
    ts = series.index
    return pd.DataFrame(
        {"price": series.to_numpy(), "hour": ts.hour, "month": ts.month}
    ).pivot_table(index="hour", columns="month", values="price", aggfunc=agg)


def base_color(carrier: str) -> str:
    if carrier == "AC":
        return house_style.BASES["elec"]
    if carrier == "H2":
        return house_style.BASES["h2"]
    return house_style.color_for(carrier)


def main() -> None:  # noqa: PLR0915 (ported verbatim from zygon's price_heatmap main)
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
    carrier = p["bus_carrier"]
    series = carrier_series(n, carrier)
    if series is None:
        sys.exit(
            f"error: no {carrier!r} buses in this network -- pass a carrier "
            "from n.buses.carrier via --params"
        )
    g = grid(series, p["agg"])
    ref_series = carrier_series(ref, carrier) if ref is not None else None
    rg = grid(ref_series, p["agg"]) if ref_series is not None else None

    panels = ([(rg, "reference")] if rg is not None else []) + [
        (g, "run" if rg is not None else None)
    ]
    vmin = min(float(x.to_numpy().min()) for x, _ in panels)
    vmax = max(float(x.to_numpy().max()) for x, _ in panels)
    cmap = house_style.region_cmap(base_color(carrier))
    title = p["title"] or (
        f"{house_style.label_for(carrier)} price shape -- {p['agg']} by hour and month"
    )

    def draw(ax: Axes, gg: pd.DataFrame, label: str | None) -> QuadMesh:
        im = ax.pcolormesh(
            np.arange(len(gg.columns) + 1),
            np.arange(len(gg.index) + 1),
            gg.to_numpy(),
            cmap=cmap,
            vmin=vmin,
            vmax=vmax,
        )
        ax.set_xticks(
            np.arange(len(gg.columns)) + 0.5,
            [MONTHS[m - 1] for m in gg.columns],
            fontsize=8,
        )
        ax.set_yticks(np.arange(len(gg.index)) + 0.5, gg.index, fontsize=8)
        ax.grid(visible=False)
        if label:
            ax.set_title(label, loc="left", fontsize=9)
        return im

    if rg is None:
        fig, ax = plt.subplots(figsize=(7.5, 4.6))
        im = draw(ax, g, None)
        ax.set_ylabel("hour of day")
        ax.set_title(title, loc="left")
        cb = fig.colorbar(im, ax=ax, shrink=0.85, pad=0.02)
    else:
        fig, (axl, axr) = plt.subplots(1, 2, sharey=True, figsize=(12.6, 4.8))
        draw(axl, rg, "reference")
        im = draw(axr, g, "run")
        axl.set_ylabel("hour of day")
        # colorbar AFTER suptitle's one-shot tight_layout: it steals its
        # space from the settled axes instead of being re-laid-out over them
        lib.suptitle(fig, title)
        cb = fig.colorbar(im, ax=[axl, axr], shrink=0.85, pad=0.02)
    cb.set_label("EUR/MWh")
    cb.outline.set_visible(False)

    go = lib.try_plotly()
    pfig = None
    if go:
        scale = [
            [0.0, house_style.shade(base_color(carrier), 0.84)],
            [0.7, house_style.shade(base_color(carrier), 0.0)],
            [1.0, house_style.shade(base_color(carrier), -0.12)],
        ]
        traces = []
        for k, (gg, label) in enumerate(panels):
            traces.append(
                go.Heatmap(
                    z=gg.to_numpy(),
                    x=[MONTHS[m - 1] for m in gg.columns],
                    y=list(gg.index),
                    colorscale=scale,
                    zmin=vmin,
                    zmax=vmax,
                    name=label or "run",
                    showscale=(k == 0),
                    xaxis=f"x{k + 1 if k else ''}",
                    yaxis=f"y{k + 1 if k else ''}",
                )
            )
        pfig = go.Figure(traces)
        pfig.update_layout(
            template="plotly_white", title=title, yaxis_title="hour of day"
        )
        if len(panels) > 1:
            pfig.update_layout(
                grid={"rows": 1, "columns": len(panels), "pattern": "independent"}
            )

    hr, mo = np.unravel_index(np.nanargmax(g.to_numpy()), g.to_numpy().shape)
    zero_share = float((series < _ZERO_PRICE_EUR_MWH).mean() * 100)
    caption = (
        f"Peak {p['agg']} cell {float(g.to_numpy()[hr, mo]):,.1f} EUR/MWh "
        f"({MONTHS[g.columns[mo] - 1]}, hour {g.index[hr]:02d}); "
        f"{zero_share:.1f}% of hours below {_ZERO_PRICE_EUR_MWH:g} EUR/MWh. "
        "Buses within the carrier weighted equally. Statistics live in "
        f"price_duration. {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "peak_cell_eur_mwh": round(float(g.to_numpy()[hr, mo]), 1),
        "peak_cell_month": MONTHS[g.columns[mo] - 1],
        "peak_cell_hour": int(g.index[hr]),
        "zero_price_share_pct": round(zero_share, 1),
    }
    if rg is not None:
        numbers["reference_peak_cell_eur_mwh"] = round(float(rg.to_numpy().max()), 1)

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
