#!/usr/bin/env python
"""compare_runs: baseline vs run, per carrier. The result figure.

Grouped bars of the reference network against a second network for one
metric -- the figure that shows an intervention did what it claimed.
--network/--source is the reference (baseline); --network-b/--source-b is
the run.

Ported from zygon's plots/compare_runs.py onto the --source/--reference
CLI contract (lib.py's module docstring): need_second_network=True adds
--network-b/--source-b, replacing zygon's --baseline vs --network-b shape.

    python -m pypsa_app.plots.cards.compare_runs --network NC \
        --source '{"kind": "network"}' --network-b NC2 \
        --source-b '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from pypsa_app.plots import lib

if TYPE_CHECKING:
    import pypsa

_NEGLIGIBLE = 1e-3  # generation/capacity below this rounds to nothing

PLOT_ID = "compare_runs"
SCHEMA = {
    "metric": {
        "type": str,
        "default": "capacity",
        "choices": ["capacity", "energy"],
        "help": "capacity (GW installed) or energy (TWh generated)",
    },
    "label_a": {"type": str, "default": "baseline", "help": "reference label"},
    "label_b": {"type": str, "default": "study", "help": "run label"},
    "top": {
        "type": int,
        "default": 12,
        "help": "show the N carriers largest in either network",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}


def generation_twh(n: pypsa.Network) -> dict[str, float]:
    """Electricity generated per carrier (power-sector units only -- fuel
    supply pseudo-generators on gas/oil buses are excluded)."""
    out: dict[str, float] = {}
    keep = lib.elec_buses(n)
    gen = n.generators_t.p
    gdf = n.generators[
        n.generators.bus.isin(keep) & ~n.generators.carrier.isin(lib.PSEUDO_CARRIERS)
    ]
    if not gen.empty and not gdf.empty:
        by = gen[gdf.index].T.groupby(gdf.carrier).sum().T
        for c in by.columns:
            out[c] = out.get(c, 0.0) + lib.energy_twh(by[c], n)
    sto = n.storage_units_t.p
    sdf = (
        n.storage_units[n.storage_units.bus.isin(keep)]
        if not n.storage_units.empty
        else n.storage_units
    )
    if not sto.empty and not sdf.empty:
        by = sto[sdf.index].clip(lower=0).T.groupby(sdf.carrier).sum().T
        for c in by.columns:
            out[c] = out.get(c, 0.0) + lib.energy_twh(by[c], n)
    return {k: round(v, 2) for k, v in out.items() if abs(v) > _NEGLIGIBLE}


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA, need_second_network=True)
    p = args.p
    n_a, n_b = lib.load_network(args.network), lib.load_network(args.network_b)
    plt = lib.style()

    if p["metric"] == "capacity":
        a, b = lib.capacity_gw(n_a), lib.capacity_gw(n_b)
    else:
        a, b = generation_twh(n_a), generation_twh(n_b)
    unit = "GW" if p["metric"] == "capacity" else "TWh"

    carriers = sorted(set(a) | set(b), key=lambda c: -max(a.get(c, 0), b.get(c, 0)))
    carriers = carriers[: p["top"]]

    title = p["title"] or (
        f"{p['metric'].capitalize()} — {p['label_a']} vs {p['label_b']}"
    )
    cols = lib.carrier_colors(n_b, carriers)
    fig, pfig, deltas = lib.barh_vs(
        plt,
        {c: b.get(c, 0.0) for c in carriers},
        {c: a.get(c, 0.0) for c in carriers},
        cols,
        unit,
        title,
        run_label=p["label_b"],
        ref_label=p["label_a"],
    )

    moved = {c: d for c, d in (deltas or {}).items() if abs(d) > _NEGLIGIBLE}
    top_moved = sorted(moved.items(), key=lambda kv: -abs(kv[1]))[:4]
    caption = (
        f"{p['metric']} per carrier, {p['label_b']} (filled bars) vs "
        f"{p['label_a']} (tick marks); signed labels = delta ({unit}). "
        "Largest changes: "
        + ", ".join(f"{c} {d:+,.1f}" for c, d in top_moved)
        + f". {lib.resolution_note(n_b)}."
    )

    source = cast("lib.Source", {"reference": args.source, "run": args.source_b})
    numbers: dict[str, object] = {
        "metric": p["metric"],
        "unit": unit,
        p["label_a"]: a,
        p["label_b"]: b,
        "delta": deltas,
    }
    lib.finish(args.outdir, PLOT_ID, p, source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
