#!/usr/bin/env python
"""capacity_mix: installed capacity by carrier (GW), one network.

The reference anchor for "here is your system today", or a run's optimized
build-out. Generators + storage units, p_nom_opt when solved. A network
renders against --reference automatically (grey bars + orange deltas),
--reference none disables the comparison.

Ported from zygon's plots/capacity_mix.py onto the --source/--reference
CLI contract (lib.py's module docstring): the smallest card, chosen to
prove the harness because it exercises barh_vs, refs and the reference
path.

    python -m pypsa_app.plots.cards.capacity_mix --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from pypsa_app.plots import lib

PLOT_ID = "capacity_mix"
SCHEMA = {
    "optimised": {
        "type": bool,
        "default": True,
        "help": "p_nom_opt (solved) vs p_nom (as-built)",
    },
    "top": {"type": int, "default": 15, "help": "show the N largest carriers"},
    "sector": {
        "type": str,
        "default": "power",
        "choices": ["power", "all"],
        "help": "power = electricity buses only (sector-coupled "
        "networks model fuel supply as pseudo-generators)",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("GW", "carrier"),
}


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

    caps = lib.capacity_gw(n, optimised=p["optimised"], sector=p["sector"])
    shown = dict(list(caps.items())[: p["top"]])
    ref_caps = None
    if ref is not None:
        ref_all = lib.capacity_gw(ref, optimised=p["optimised"], sector=p["sector"])
        ref_caps = {
            c: ref_all.get(c, 0.0)
            for c in set(shown) | set(dict(list(ref_all.items())[: p["top"]]))
        }

    title = p["title"] or (
        f"Installed capacity by technology — {sum(caps.values()):,.1f} GW"
        + (" vs reference" if ref_caps is not None else " total")
    )
    cols = lib.carrier_colors(n, list(shown) + list(ref_caps or {}))
    fig, pfig, deltas = lib.barh_vs(
        plt, shown, ref_caps, cols, "GW", title, refs=p["refs"]
    )

    caption = (
        f"{len(shown)} carriers, {sum(caps.values()):,.1f} GW total"
        + ("; ticks = reference, signed labels = delta" if ref_caps is not None else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, object] = {"capacity_gw": caps}
    if p["refs"]:
        numbers["references"] = p["refs"]
    if ref_caps is not None:
        numbers["reference_capacity_gw"] = ref_caps
        numbers["delta_gw"] = deltas

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
