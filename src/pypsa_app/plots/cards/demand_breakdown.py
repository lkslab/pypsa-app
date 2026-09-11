#!/usr/bin/env python
"""demand_breakdown: annual demand (TWh/a) per load carrier, one network.

Validation card (enderpearl block 02): what the study is asked to serve,
split by demand carrier. Complements demand_validation (which shows the
total's time shape). A network renders against --reference automatically,
a demand delta here means the bundle changed the ask.

Ported from zygon's plots/demand_breakdown.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.demand_breakdown --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.plots import lib

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "demand_breakdown"
SCHEMA = {
    "min_twh": {
        "type": float,
        "default": 0.5,
        "help": "drop demand groups below this annual TWh",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("TWh/a", "carrier"),
}


def demand_twh(n: pypsa.Network, min_twh: float) -> tuple[dict[str, float], float]:
    _, by_carrier = lib.total_load(n)
    twh = {c: lib.energy_twh(s, n) for c, s in by_carrier.items()}
    shown = {
        c: v for c, v in sorted(twh.items(), key=lambda kv: -kv[1]) if v >= min_twh
    }
    return shown, sum(twh.values())


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    p["refs"] = lib.check_refs(p["refs"], PLOT_ID, "carrier")
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    shown, total = demand_twh(n, p["min_twh"])
    ref_shown = None
    if ref is not None:
        ref_shown, _ = demand_twh(ref, p["min_twh"])

    title = p["title"] or (
        f"Annual demand by carrier — {total:,.1f} TWh/a"
        + (" vs reference" if ref_shown is not None else " total")
    )
    cols = lib.carrier_colors(n, list(shown) + list(ref_shown or {}))
    fig, pfig, deltas = lib.barh_vs(
        plt, shown, ref_shown, cols, "TWh/a", title, refs=p["refs"]
    )

    caption = (
        f"{len(shown)} demand groups, {total:,.1f} TWh/a total"
        + (
            "; ticks = reference, signed labels = delta"
            if ref_shown is not None
            else ""
        )
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, object] = {
        "demand_twh": {k: round(v, 2) for k, v in shown.items()},
        "total_twh": round(total, 2),
    }
    if p["refs"]:
        numbers["references"] = p["refs"]
    if ref_shown is not None:
        numbers["reference_demand_twh"] = {k: round(v, 2) for k, v in ref_shown.items()}
        numbers["delta_twh"] = deltas

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
