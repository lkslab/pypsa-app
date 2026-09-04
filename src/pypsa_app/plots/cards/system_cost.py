#!/usr/bin/env python
"""system_cost: annualised system cost by carrier (capex + opex).

Results card: where the money goes. capex is the annualised capital cost
of built capacity, opex the operational cost of the dispatch; the
objective is reported alongside (it excludes brownfield sunk capex, so
total != objective by construction -- that gap is stated, not hidden).

Ported from zygon's plots/system_cost.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.system_cost --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "system_cost"
SCHEMA = {
    "top": {
        "type": int,
        "default": 14,
        "help": "carriers to show; rest grouped as 'other'",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("bn EUR/a", "carrier"),
}


CostByCarrier = tuple[dict[str, float], dict[str, float], dict[str, float]]


def cost_by_carrier(n: pypsa.Network) -> CostByCarrier:
    """({carrier: bn EUR/a}, capex EUR, opex EUR) -- annualised capex+opex."""
    capex_s = n.statistics.capex()
    opex_s = n.statistics.opex()
    if hasattr(capex_s.index, "names") and "carrier" in (capex_s.index.names or []):
        capex_s = capex_s.groupby(level="carrier").sum()
    if hasattr(opex_s.index, "names") and "carrier" in (opex_s.index.names or []):
        opex_s = opex_s.groupby(level="carrier").sum()
    capex = {str(k): float(v) for k, v in capex_s.items()}
    opex = {str(k): float(v) for k, v in opex_s.items()}
    total_by = {
        c: (capex.get(c, 0.0) + opex.get(c, 0.0)) / 1e9 for c in set(capex) | set(opex)
    }
    return dict(sorted(total_by.items(), key=lambda kv: -kv[1])), capex, opex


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

    total_by, capex, opex = cost_by_carrier(n)
    total = sum(total_by.values())
    keep = dict(list(total_by.items())[: p["top"]])
    rest = sum(v for c, v in total_by.items() if c not in keep)
    if rest > 0:
        keep["other"] = rest

    ref_keep = None
    ref_obj = None
    if ref is not None:
        rtot, _ref_capex, _ref_opex = cost_by_carrier(ref)
        ref_keep = {c: rtot.get(c, 0.0) for c in keep if c != "other"}
        ref_keep["other"] = sum(v for c, v in rtot.items() if c not in keep)
        ref_obj = (getattr(ref, "objective", 0) or 0) / 1e9

    obj = (getattr(n, "objective", 0) or 0) / 1e9
    cols = lib.carrier_colors(n, [c for c in keep if c != "other"])
    cols["other"] = house_style.color_for("other")
    title = p["title"] or (
        f"System cost -- {total:,.2f} bn EUR/a (objective {obj:,.2f} bn)"
        + (" vs baseline" if ref_keep is not None else "")
    )
    fig, pfig, deltas = lib.barh_vs(
        plt, keep, ref_keep, cols, "bn EUR/a", title, fmt="{:,.2f}", refs=p["refs"]
    )

    caption = (
        f"capex+opex {total:,.2f} bn EUR/a vs objective {obj:,.2f} bn -- the "
        "objective excludes brownfield sunk capex, so a gap is expected"
        + ("; ticks = baseline, signed labels = delta" if ref_keep is not None else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "capex_bn": {k: round(v / 1e9, 3) for k, v in capex.items()},
        "opex_bn": {k: round(v / 1e9, 3) for k, v in opex.items()},
        "total_bn": round(total, 3),
        "objective_bn": round(obj, 3),
    }
    if p["refs"]:
        numbers["references"] = p["refs"]
    if ref_keep is not None:
        numbers["baseline_total_bn"] = {k: round(v, 3) for k, v in ref_keep.items()}
        numbers["baseline_objective_bn"] = round(ref_obj or 0.0, 3)
        numbers["delta_bn"] = deltas

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
