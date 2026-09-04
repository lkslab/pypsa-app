#!/usr/bin/env python
"""pathway_expansion: installed capacity per planning horizon, one figure.

THE pathway card: for multi-horizon studies (myopic foresight, one
network per horizon) it shows, per carrier, one bar per horizon, split
into capacity CARRIED into the horizon (solid) vs NEW BUILD in that
horizon (hatched, build_year == horizon); capacity RETIRED since the
previous horizon (present then, gone now) hangs below the axis in
reverse hatching, so total(h) = total(prev) - retired + built is read
directly off the figure. Generators + storage units on electricity buses
(the sector chain's fuel pseudo-generators are excluded by the power
filter).

Horizons parse from the network filenames (last 4-digit year); override
with --params '{"horizons": [2030, 2050]}' when names carry no year.

Ported from zygon's plots/pathway_expansion.py onto lib.parse_multi_args
(lib.py's module docstring): drops zygon's private argparse and its
--network single-multi-investment-period (perfect foresight) path,
accepting one or more --networks (min_networks=1) instead.

    python -m pypsa_app.plots.cards.pathway_expansion \
        --networks NC_2030.nc,NC_2050.nc \
        --sources '[{"kind": "network"}, {"kind": "network"}]' \
        --params '{"horizons": [2030, 2050]}' --outdir DIR
"""

from __future__ import annotations

import re
import sys
from itertools import pairwise
from typing import TYPE_CHECKING, Any, cast

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "pathway_expansion"
SCHEMA = {
    "optimised": {
        "type": bool,
        "default": True,
        "help": "p_nom_opt (solved) vs p_nom (as-built)",
    },
    "top": {
        "type": int,
        "default": 10,
        "help": "show the N largest carriers (max across horizons)",
    },
    "sector": {
        "type": str,
        "default": "power",
        "choices": ["power", "all"],
        "help": "power = electricity buses only",
    },
    "horizons": {
        "type": list,
        "default": [],
        "help": "override the filename-parsed horizon years, same order as --networks",
    },
    "title": {"type": str, "default": "", "help": "title override"},
}
YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_NEGLIGIBLE = 1e-3  # capacity below this rounds to nothing
# below this many investment_periods a single network reads as one horizon;
# at or above it, per-period (perfect foresight) rendering would be needed,
# which this port does not implement -- see the guard in main()
_MULTI_PERIOD_FLOOR = 2


def carrier_caps(
    n: pypsa.Network, *, optimised: bool, sector: str, build_year: int | None = None
) -> dict[str, float]:
    """{carrier: GW} over generators+storage_units on power buses;
    build_year filters to that cohort (new build of the horizon)."""
    out: dict[str, float] = {}
    keep = lib.elec_buses(n) if sector == "power" else None
    for comp in ("generators", "storage_units"):
        df = getattr(n, comp)
        if df.empty:
            continue
        if keep is not None and "bus" in df:
            df = df[df.bus.isin(keep)]
        df = df[~df.carrier.isin(lib.PSEUDO_CARRIERS)]
        if build_year is not None and "build_year" in df:
            df = df[df.build_year == build_year]
        col = (
            "p_nom_opt"
            if optimised and "p_nom_opt" in df and df["p_nom_opt"].notna().any()
            else "p_nom"
        )
        for k, v in df.groupby("carrier")[col].sum().items():
            out[k] = out.get(k, 0.0) + float(v) / 1e3
    return {k: round(v, 3) for k, v in out.items() if v > _NEGLIGIBLE}


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's pathway_expansion main)
    args = lib.parse_multi_args(PLOT_ID, SCHEMA, min_networks=1)
    p = args.p

    horizons_raw: list[int | None] = [int(h) for h in p["horizons"]] or [
        int(YEAR_RE.findall(pt.stem)[-1]) if YEAR_RE.findall(pt.stem) else None
        for pt in args.paths
    ]
    if None in horizons_raw:
        sys.exit(
            "error: no year in a network filename -- pass --params "
            "'{\"horizons\": [...]}'"
        )
    horizons_typed = cast("list[int]", horizons_raw)
    order = sorted(range(len(args.paths)), key=lambda i: horizons_typed[i])
    paths = [args.paths[i] for i in order]
    sources = [args.sources[i] for i in order]
    horizons = [horizons_typed[i] for i in order]

    plt = lib.style()
    totals: dict[int, dict[str, float]] = {}
    news: dict[int, dict[str, float]] = {}
    first_n: pypsa.Network | None = None
    for h, pt in zip(horizons, paths, strict=True):
        n = lib.load_network(pt)
        if len(paths) == 1 and len(n.investment_periods) >= _MULTI_PERIOD_FLOOR:
            sys.exit(
                "error: this network carries multiple investment_periods -- "
                "per-period pathway rendering is not supported; pass one "
                "network per horizon instead"
            )
        first_n = first_n or n
        totals[h] = carrier_caps(n, optimised=p["optimised"], sector=p["sector"])
        news[h] = carrier_caps(
            n, optimised=p["optimised"], sector=p["sector"], build_year=h
        )
    if first_n is None:
        sys.exit("error: no networks to plot")

    retired: dict[int, dict[str, float]] = {}
    for prev, h in pairwise(horizons):
        # retired since prev = what existed then minus what survived into h
        # (carried = total minus this horizon's own build)
        ret_since_prev: dict[str, float] = {}
        for c in set(totals[prev]) | set(totals[h]):
            carried_c = totals[h].get(c, 0.0) - news[h].get(c, 0.0)
            v = totals[prev].get(c, 0.0) - carried_c
            if v > _NEGLIGIBLE:
                ret_since_prev[c] = round(v, 3)
        retired[h] = ret_since_prev

    carriers = sorted(
        {c for t in totals.values() for c in t},
        key=lambda c: -max(t.get(c, 0.0) for t in totals.values()),
    )[: p["top"]]

    nh = len(horizons)
    shades = house_style.horizon_shades(nh)
    width = 0.8 / nh
    fig, ax = plt.subplots(figsize=(max(9, 1.1 * len(carriers)), 5.4))
    x = list(range(len(carriers)))
    peak = max(max(totals[hh].values() or [1]) for hh in horizons)
    for j, h in enumerate(horizons):
        offs = [xi - 0.4 + width * (j + 0.5) for xi in x]
        tot_vals = [totals[h].get(c, 0.0) for c in carriers]
        new_vals = [
            min(news[h].get(c, 0.0), t) for c, t in zip(carriers, tot_vals, strict=True)
        ]
        carried_vals = [t - nb for t, nb in zip(tot_vals, new_vals, strict=True)]
        shade = shades[j]
        ax.bar(
            offs,
            carried_vals,
            width=width * 0.92,
            color=shade,
            label=f"{h} carried",
            zorder=3,
        )
        ax.bar(
            offs,
            new_vals,
            width=width * 0.92,
            bottom=carried_vals,
            color=shade,
            hatch="///",
            edgecolor="white",
            linewidth=0.4,
            label=f"{h} new build",
            zorder=3,
        )
        ret_vals = [-retired.get(h, {}).get(c, 0.0) for c in carriers]
        if any(ret_vals):
            ax.bar(
                offs,
                ret_vals,
                width=width * 0.92,
                color=shade,
                alpha=0.45,
                hatch="\\\\\\",
                edgecolor="white",
                linewidth=0.4,
                label=f"{h} retired",
                zorder=3,
            )
        for xo, t, r in zip(offs, tot_vals, ret_vals, strict=True):
            if t > 0.01 * peak:
                ax.text(
                    xo,
                    t,
                    f"{t:,.0f}",
                    ha="center",
                    va="bottom",
                    fontsize=8,
                    color=house_style.THEME["ink"],
                )
            if -r > 0.01 * peak:
                ax.text(
                    xo,
                    r,
                    f"−{-r:,.0f}",  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
                    ha="center",
                    va="top",
                    fontsize=8,
                    color=house_style.THEME["delta"],
                )
    ax.set_xticks(x)
    ax.set_xticklabels(
        [house_style.label_for(c) for c in carriers], rotation=25, ha="right"
    )
    ax.set_ylabel("GW")
    ax.axhline(0, color=house_style.THEME["zero"], linewidth=1.4, zorder=5)
    title = p["title"] or "Installed capacity by planning horizon"
    ax.set_title(title)
    ax.legend(fontsize=9, ncol=nh)

    go = lib.try_plotly()
    pfig = None
    if go:
        traces = []
        for j, h in enumerate(horizons):
            shade = shades[j]
            tot_by_c = {c: totals[h].get(c, 0.0) for c in carriers}
            new_by_c = {c: min(news[h].get(c, 0.0), tot_by_c[c]) for c in carriers}
            disp = [house_style.label_for(c) for c in carriers]
            traces.append(
                go.Bar(
                    name=f"{h} carried",
                    x=disp,
                    y=[tot_by_c[c] - new_by_c[c] for c in carriers],
                    offsetgroup=str(h),
                    marker_color=shade,
                )
            )
            traces.append(
                go.Bar(
                    name=f"{h} new build",
                    x=disp,
                    y=[new_by_c[c] for c in carriers],
                    offsetgroup=str(h),
                    base=None,
                    marker_color=shade,
                    marker_pattern_shape="/",
                )
            )
            ret_h = retired.get(h, {})
            if any(ret_h.get(c, 0.0) for c in carriers):
                traces.append(
                    go.Bar(
                        name=f"{h} retired",
                        x=disp,
                        y=[-ret_h.get(c, 0.0) for c in carriers],
                        offsetgroup=str(h),
                        marker_color=shade,
                        opacity=0.45,
                        marker_pattern_shape="\\",
                    )
                )
        pfig = go.Figure(data=traces)
        pfig.update_layout(
            barmode="stack", title=title, yaxis_title="GW", template="plotly_white"
        )

    growth = {
        c: round(totals[horizons[-1]].get(c, 0.0) - totals[horizons[0]].get(c, 0.0), 1)
        for c in carriers
    }
    top_growth = sorted(growth.items(), key=lambda kv: -abs(kv[1]))[:4]
    ret_by_c: dict[str, float] = {}
    for h in horizons[1:]:
        for c, v in retired.get(h, {}).items():
            ret_by_c[c] = round(ret_by_c.get(c, 0.0) + v, 1)
    top_ret = sorted(
        ((c, v) for c, v in ret_by_c.items() if c in carriers and v >= 0.05),  # noqa: PLR2004 (ported small-retirement floor from zygon's pathway_expansion)
        key=lambda kv: -kv[1],
    )[:3]
    caption = (
        f"{len(carriers)} carriers over horizons {horizons}; solid = carried "
        "into the horizon, hatched = built in it, below the axis = retired "
        "since the previous horizon. Largest growth: "
        + ", ".join(f"{c} {v:+,.1f} GW" for c, v in top_growth)
        + (
            ". Largest retirement: "
            + ", ".join(f"{c} −{v:,.1f} GW" for c, v in top_ret)  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
            if top_ret
            else ". No retirements between horizons"
        )
        + f". {lib.resolution_note(first_n)}."
    )
    source = cast("lib.Source", {"networks": sources, "horizons": horizons})
    numbers: dict[str, Any] = {
        "total_gw": {str(h): totals[h] for h in horizons},
        "new_build_gw": {str(h): news[h] for h in horizons},
        "retired_gw": {str(h): retired[h] for h in horizons[1:]},
        "growth_first_to_last_gw": growth,
    }
    lib.finish(args.outdir, PLOT_ID, p, source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
