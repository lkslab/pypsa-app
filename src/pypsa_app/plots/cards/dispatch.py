#!/usr/bin/env python
"""dispatch: stacked generation by carrier over time, load line on top.

Results card: HOW the system met demand hour by hour, the picture that
explains storage cycling, curtailment and peaker use. Generators + storage
discharge on electricity buses, stacked, total load as a dashed line.

Ported from zygon's plots/dispatch.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.dispatch --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa
    from matplotlib.axes import Axes

PLOT_ID = "dispatch"
SCHEMA = {
    "top": {
        "type": int,
        "default": 10,
        "help": "largest carriers stacked individually; rest grouped as 'other'",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

Stack = tuple[pd.DataFrame, list[str], pd.Series, pd.Series]


def stack_of(n: pypsa.Network, top: int) -> Stack:
    """(stack GW df, keep list, energy TWh series, elec load GW series)."""
    elec = lib.elec_buses(n)
    gen = n.generators[
        n.generators.bus.isin(elec) & ~n.generators.carrier.isin(lib.PSEUDO_CARRIERS)
    ]
    cols_present = [c for c in gen.index if c in n.generators_t.p.columns]
    if not cols_present:
        sys.exit(
            "error: network has no dispatch time series (generators_t.p "
            "empty -- is it solved?)"
        )
    by_carrier = (
        n.generators_t.p[cols_present]
        .T.groupby(gen.carrier.reindex(cols_present))
        .sum()
        .T
        / 1e3
    )  # GW
    if not n.storage_units.empty:
        su = n.storage_units[n.storage_units.bus.isin(elec)]
        su_cols = [c for c in su.index if c in n.storage_units_t.p.columns]
        sp = n.storage_units_t.p[su_cols]
        if not sp.empty:
            dis = (
                sp.clip(lower=0).T.groupby(su.carrier.reindex(sp.columns)).sum().T / 1e3
            )
            for c in dis.columns:
                by_carrier[c] = by_carrier.get(c, 0.0) + dis[c]
    # TWh: snapshot-weighted energy over the plotted period
    energy = by_carrier.multiply(n.snapshot_weightings.objective, axis=0).sum() / 1e3
    order = energy.sort_values(ascending=False)
    keep = list(order.index[:top])
    if len(order) > top:
        by_carrier["other"] = by_carrier[order.index[top:]].sum(axis=1)
        keep.append("other")
    stack = by_carrier[keep].clip(lower=0)
    eload = n.loads[n.loads.bus.isin(elec)]
    ldyn = n.loads_t.p_set
    lseries = (
        pd.DataFrame(
            {
                name: (
                    ldyn[name]
                    if name in ldyn.columns
                    else pd.Series(n.loads.loc[name, "p_set"], index=n.snapshots)
                )
                for name in eload.index
            }
        ).sum(axis=1)
        / 1e3
    )
    return stack, keep, order, lseries


def draw_panel(
    ax: Axes,
    n: pypsa.Network,
    stack: pd.DataFrame,
    keep: list[str],
    lseries: pd.Series,
    cols: dict[str, str],
    label: str,
) -> None:
    ax.stackplot(
        range(len(stack)),
        [stack[c].to_numpy() for c in keep],
        labels=[house_style.label_for(c) for c in keep],
        colors=[cols[c] for c in keep],
        alpha=0.9,
    )
    ax.plot(
        range(len(lseries)),
        lseries.to_numpy(),
        ls="--",
        color=house_style.THEME["ink"],
        lw=1.5,
        label="electricity load",
    )
    ticks = list(range(0, len(stack), max(len(stack) // 8, 1)))
    ax.set_xticks(ticks)
    ax.set_xticklabels(
        [str(n.snapshots[i])[:16] for i in ticks], rotation=25, ha="right", fontsize=9
    )
    ax.set_ylabel(f"GW -- {label}" if label else "GW")
    ax.margins(x=0)


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    stack, keep, order, lseries = stack_of(n, p["top"])
    ref_stack: Stack | None = None
    if ref is not None:
        ref_stack = stack_of(ref, p["top"])
    all_carriers = keep + (ref_stack[1] if ref_stack else [])
    cols = lib.carrier_colors(n, list(dict.fromkeys(all_carriers)))
    peak = float(lseries.max())
    title = p["title"] or (
        f"Dispatch -- peak electricity load {peak:,.1f} GW"
        + (" (top: reference, bottom: run)" if ref_stack else "")
    )
    if ref_stack is None:
        fig, ax = plt.subplots(figsize=(11, 4.8))
        draw_panel(ax, n, stack, keep, lseries, cols, "")
        ax.legend(loc="upper left", bbox_to_anchor=(1.005, 1), fontsize=9)
        ax.set_title(title, fontsize=16, wrap=True)
    elif ref is not None:
        rstack, rkeep, _rorder, rload = ref_stack
        fig, (ax0, ax1) = plt.subplots(2, 1, figsize=(11, 8), sharey=True)
        draw_panel(ax0, ref, rstack, rkeep, rload, cols, "reference")
        draw_panel(ax1, n, stack, keep, lseries, cols, "run")
        ax0.legend(loc="upper left", bbox_to_anchor=(1.005, 1), fontsize=9)
        ax0.set_title(title, fontsize=16, wrap=True)

    caption = (
        "Stacked generation (generators + storage discharge) on electricity "
        "buses; dashed line = electricity load"
        + ("; reference panel above the run" if ref_stack else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "generation_twh": {k: round(float(v), 2) for k, v in order.items()},
        "peak_load_gw": round(peak, 2),
    }
    if ref_stack is not None:
        numbers["reference_generation_twh"] = {
            k: round(float(v), 2) for k, v in ref_stack[2].items()
        }

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
