#!/usr/bin/env python
"""demand_validation: THE mandatory pre-bundle card.

Shows the total demand the study will optimize against: load time series at
model resolution, annual energy (TWh) and peak (GW) headline numbers, split
by load carrier when the network carries more than one (sector-coupled
networks). The bundle's agreed demand transformation (a scale factor) is
overlaid dashed, so the user signs off on the ACTUAL optimization input --
and a post-run re-render against the run's own network exposes any silent
demand-side config failure (intended vs realized).

Ported from zygon's plots/demand_validation.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.demand_validation --network NC \
        --source '{"kind": "network"}' \
        --params '{"scale": 1.28, "scale_label": "agreed 2035 demand"}' \
        --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pandas as pd

PLOT_ID = "demand_validation"
SCHEMA = {
    "scale": {
        "type": float,
        "default": 1.0,
        "help": "bundle's demand transformation, 1.0 = none",
    },
    "scale_label": {
        "type": str,
        "default": "",
        "help": "legend label for the scaled overlay",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

# beyond this many snapshots a raw line is an unreadable smear (a full
# hourly year is 8760): draw the weekly mean thick with the within-week
# min-max envelope shaded -- the envelope keeps the fluctuation, and its
# asymmetry around the mean keeps the direction
LONG_SNAPSHOTS = 800


def weekly(series: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    """(mean, min, max) of a snapshot series, 7-day bins."""
    r = series.resample("7D")
    return r.mean(), r.min(), r.max()


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's demand_validation main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    total, by_carrier = lib.total_load(n)
    annual = lib.energy_twh(total, n)
    peak = float(total.max()) / 1e3
    scaled = p["scale"] != 1.0
    ref_total, ref_annual = None, None
    if ref is not None:
        ref_total, _ = lib.total_load(ref)
        ref_annual = lib.energy_twh(ref_total, ref)

    title = p["title"] or (
        "Total demand the model optimizes against — "
        f"{annual:,.0f} TWh/yr, peak {peak:,.1f} GW"
        + (
            f" (×{p['scale']:g} = {annual * p['scale']:,.0f} TWh/yr)"  # noqa: RUF001 (vendored design handoff: a typographic multiplication sign, not x)
            if scaled
            else ""
        )
    )

    long_run = len(n.snapshots) > LONG_SNAPSHOTS
    fig, ax = plt.subplots()
    if by_carrier.shape[1] > 1:
        cols = lib.carrier_colors(n, list(by_carrier.columns))
        stack = [
            weekly(by_carrier[c] / 1e3)[0] if long_run else by_carrier[c] / 1e3
            for c in by_carrier.columns
        ]
        ax.stackplot(
            stack[0].index if long_run else n.snapshots,
            stack,
            labels=[house_style.label_for(c) for c in by_carrier.columns],
            colors=[cols[c] for c in by_carrier.columns],
            alpha=0.85,
        )
        if long_run:
            mean, lo, hi = weekly(total / 1e3)
            ax.fill_between(
                mean.index,
                lo,
                hi,
                color=house_style.THEME["soft"],
                alpha=0.14,
                lw=0,
                label="hourly range",
            )
    elif long_run:
        mean, lo, hi = weekly(total / 1e3)
        ax.fill_between(
            mean.index,
            lo,
            hi,
            color=house_style.BASES["elec"],
            alpha=0.16,
            lw=0,
            label="hourly range",
        )
        ax.plot(
            mean.index,
            mean,
            color=house_style.BASES["elec"],
            lw=2.4,
            label="total load (weekly mean)",
        )
    else:
        ax.plot(
            n.snapshots,
            total / 1e3,
            color=house_style.BASES["elec"],
            lw=1.5,
            label="total load",
        )
    if scaled:
        s = (
            weekly(total * p["scale"] / 1e3)[0]
            if long_run
            else total * p["scale"] / 1e3
        )
        ax.plot(
            s.index,
            s,
            color=house_style.THEME["delta"],
            lw=2.0 if long_run else 1.5,
            ls="--",
            label=p["scale_label"] or f"scaled ×{p['scale']:g}",  # noqa: RUF001 (vendored design handoff: a typographic multiplication sign, not x)
        )
    if ref_total is not None:
        r = (
            weekly(ref_total / 1e3)[0]
            if len(ref_total) > LONG_SNAPSHOTS
            else ref_total / 1e3
        )
        ax.plot(
            r.index,
            r,
            color=house_style.THEME["baseline"],
            lw=1.3,
            ls=":",
            label=f"baseline ({ref_annual:,.0f} TWh/yr)",
        )
    ax.set_ylabel("GW")
    ax.set_title(title, fontsize=16, wrap=True)  # dynamic title runs long
    ax.legend(loc="upper right", ncols=2, fontsize=9)

    caption = (
        f"Annual demand {annual:,.0f} TWh, peak {peak:,.1f} GW"
        + (
            f"; agreed transformation ×{p['scale']:g} → "  # noqa: RUF001 (vendored design handoff: typographic multiplication sign and arrow)
            f"{annual * p['scale']:,.0f} TWh/yr"
            if scaled
            else ""
        )
        + (
            "; weekly means drawn thick, shaded band = the within-week "
            "min-max range (the raw series is too dense to read at this "
            "length)"
            if long_run
            else ""
        )
        + f". {lib.resolution_note(n)}."
    )
    numbers: dict[str, object] = {
        "annual_twh": round(annual, 1),
        "peak_gw": round(peak, 2),
        "scale": p["scale"],
        "scaled_annual_twh": round(annual * p["scale"], 1),
    }
    if ref_annual is not None:
        numbers["baseline_annual_twh"] = round(ref_annual, 1)
        numbers["delta_annual_twh"] = round(annual - ref_annual, 1)
        caption += (
            f" Baseline demand {ref_annual:,.0f} TWh/yr (dotted) — intended "
            "vs realized."
        )
    if note is not None:
        caption += f" {note}."

    go = lib.try_plotly()
    pfig = None
    if go:
        pfig = go.Figure()
        if by_carrier.shape[1] > 1:
            for c in by_carrier.columns:
                s = (
                    weekly(by_carrier[c] / 1e3)[0]
                    if long_run
                    else by_carrier[c] / 1e3
                )
                pfig.add_scatter(
                    x=s.index, y=s, name=house_style.label_for(c), stackgroup="load"
                )
        elif long_run:
            mean, lo, hi = weekly(total / 1e3)
            pfig.add_scatter(
                x=hi.index,
                y=hi,
                name="hourly max",
                line={"width": 0},
                showlegend=False,
            )
            pfig.add_scatter(
                x=lo.index, y=lo, name="hourly range", line={"width": 0},
                fill="tonexty",
            )
            pfig.add_scatter(
                x=mean.index, y=mean, name="total load (weekly mean)"
            )
        else:
            pfig.add_scatter(x=n.snapshots, y=total / 1e3, name="total load")
        if scaled:
            s = (
                weekly(total * p["scale"] / 1e3)[0]
                if long_run
                else total * p["scale"] / 1e3
            )
            pfig.add_scatter(
                x=s.index,
                y=s,
                name=p["scale_label"] or f"×{p['scale']:g}",  # noqa: RUF001 (vendored design handoff: a typographic multiplication sign, not x)
                line={"dash": "dash"},
            )
        pfig.update_layout(title=title, yaxis_title="GW", height=420)

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
