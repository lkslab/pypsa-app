#!/usr/bin/env python
"""compare_scenarios: N labelled variants, per carrier. The variant-set
figure for multi-network problems (multi-scenario runs, or any labelled
network set another method produced).

Grouped horizontal bars of one metric across every variant. The FIRST
network/label is the reference the deltas are measured against. Labels
default to lib.default_label's `{stage}-{variant}--{basename}` artifact
naming, else the file stems.

Ported from zygon's plots/compare_scenarios.py onto lib.parse_multi_args
(lib.py's module docstring): no --network/--reference, the --networks set
IS the comparison.

    python -m pypsa_app.plots.cards.compare_scenarios \
        --networks NC1,NC2,NC3 \
        --sources '[{"kind": "network"}, {"kind": "network"}, {"kind": "network"}]' \
        --labels co2-tight,co2-ref,co2-loose \
        --params '{"metric": "capacity", "top": 10}' --outdir DIR
"""

from __future__ import annotations

from typing import Any, cast

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style
from pypsa_app.plots.cards import compare_runs

PLOT_ID = "compare_scenarios"
SCHEMA = {
    "metric": {
        "type": str,
        "default": "capacity",
        "choices": ["capacity", "energy"],
        "help": "capacity (GW installed) or energy (TWh generated)",
    },
    "top": {
        "type": int,
        "default": 10,
        "help": "show the N carriers largest in any variant",
    },
    "sector": {
        "type": str,
        "default": "power",
        "choices": ["power", "all"],
        "help": "power = electricity buses only (capacity metric)",
    },
    "optimised": {
        "type": bool,
        "default": True,
        "help": "p_nom_opt (solved) vs p_nom (as-built)",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}


def main() -> None:  # noqa: PLR0915 (ported verbatim from zygon's compare_scenarios main)
    args = lib.parse_multi_args(PLOT_ID, SCHEMA)
    p, labels, paths = args.p, args.labels, args.paths

    values: dict[str, dict[str, float]] = {}
    objectives: dict[str, float] = {}
    first_n = None
    for label, pt in zip(labels, paths, strict=True):
        n = lib.load_network(pt)
        first_n = first_n or n
        if p["metric"] == "capacity":
            values[label] = lib.capacity_gw(
                n, optimised=p["optimised"], sector=p["sector"]
            )
        else:
            values[label] = compare_runs.generation_twh(n)
        obj = getattr(n, "objective", None)
        if obj is not None:
            objectives[label] = round(float(obj), 1)
    if first_n is None:
        msg = "error: no networks to plot"
        raise SystemExit(msg)
    unit = "GW" if p["metric"] == "capacity" else "TWh"
    ref = labels[0]

    carriers = sorted(
        {c for v in values.values() for c in v},
        key=lambda c: -max(v.get(c, 0.0) for v in values.values()),
    )
    carriers = carriers[: p["top"]]

    plt = lib.style()
    nv = len(labels)
    shades = house_style.horizon_shades(nv)
    height = 0.8 / nv
    fig, ax = plt.subplots(figsize=(9, (0.3 + 0.34 * nv) * max(len(carriers), 4) + 1.6))
    y = list(range(len(carriers)))[::-1]
    peak = max(max(v.values() or [1e-9]) for v in values.values())
    for j, label in enumerate(labels):
        offs = [yi + 0.4 - height * (j + 0.5) for yi in y]
        vals = [values[label].get(c, 0.0) for c in carriers]
        ax.barh(offs, vals, height=height * 0.9, color=shades[j], label=label, zorder=3)
        for yo, v in zip(offs, vals, strict=True):
            if v > 0.01 * peak:
                ax.annotate(
                    f"{v:,.1f}",
                    (v + peak * 0.012, yo),
                    ha="left",
                    va="center",
                    fontsize=8,
                    color=house_style.THEME["ink"],
                )
    ax.set_yticks(y, [house_style.label_for(c) for c in carriers])
    ax.axvline(0, color=house_style.THEME["zero"], lw=1.4, zorder=5)
    ax.set_xlabel(unit)
    ax.margins(x=0.14)
    title = p["title"] or f"{p['metric'].capitalize()} across {nv} variants (vs {ref})"
    ax.set_title(title)
    ax.legend(fontsize=9, loc="lower right")

    go = lib.try_plotly()
    pfig = None
    if go:
        pfig = go.Figure(
            [
                go.Bar(
                    name=label,
                    y=[house_style.label_for(c) for c in carriers],
                    x=[values[label].get(c, 0.0) for c in carriers],
                    orientation="h",
                    marker_color=shades[j],
                )
                for j, label in enumerate(labels)
            ]
        )
        pfig.update_layout(
            barmode="group",
            title=title,
            xaxis_title=unit,
            yaxis={"autorange": "reversed"},
            template="plotly_white",
            height=(26 * nv) * max(len(carriers), 4) + 130,
        )

    deltas = {
        label: {
            c: round(values[label].get(c, 0.0) - values[ref].get(c, 0.0), 3)
            for c in carriers
        }
        for label in labels[1:]
    }
    caption = (
        f"{p['metric']} per carrier across {nv} variants; deltas measured "
        f"against '{ref}'. Largest changes: {lib.movers(deltas, unit)}. "
        f"{lib.resolution_note(first_n)}."
    )

    source = cast(
        "lib.Source", {"networks": args.sources, "labels": labels, "reference": ref}
    )
    numbers: dict[str, Any] = {
        "metric": p["metric"],
        "unit": unit,
        "labels": labels,
        **{label: values[label] for label in labels},
        "delta_vs_reference": deltas,
    }
    if objectives:
        numbers["objective"] = objectives
    lib.finish(args.outdir, PLOT_ID, p, source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
