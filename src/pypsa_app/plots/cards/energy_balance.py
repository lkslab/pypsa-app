#!/usr/bin/env python
"""energy_balance: supply vs demand (TWh/a) at a bus carrier, one network.

Results card: who supplied the energy and who consumed it, at the chosen
bus carrier (default AC, electricity). Positive = supply, negative =
withdrawal. A network renders against --reference automatically.

Ported from zygon's plots/energy_balance.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.energy_balance --network NC \
        --source '{"kind": "network"}' \
        --params '{"bus_carrier": "low voltage"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from pypsa_app.plots import lib

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "energy_balance"
SCHEMA = {
    "bus_carrier": {
        "type": str,
        "default": "AC",
        "help": "bus carrier to balance (AC, low voltage, H2, gas, ... -- "
        "whatever the network declares)",
    },
    "min_twh": {
        "type": float,
        "default": 0.05,
        "help": "drop entries below this |TWh/a|",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("TWh/a", "carrier"),
}


def balance(n: pypsa.Network, bus_carrier: str) -> dict[str, float]:
    """{carrier: TWh/a} at the bus carrier, + supply / - withdrawal."""
    s = n.statistics.energy_balance(bus_carrier=bus_carrier, groupby_time="sum")
    if hasattr(s.index, "names") and "carrier" in (s.index.names or []):
        s = s.groupby(level="carrier").sum()
    return {str(k): float(v) / 1e6 for k, v in s.items()}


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

    if p["bus_carrier"] not in set(n.buses.carrier):
        sys.exit(
            f"error: bus_carrier '{p['bus_carrier']}' not in this "
            f"network. Present: {sorted(set(n.buses.carrier))}"
        )
    bal = balance(n, p["bus_carrier"])
    shown = {
        c: v
        for c, v in sorted(bal.items(), key=lambda kv: -kv[1])
        if abs(v) >= p["min_twh"]
    }
    supply = sum(v for v in bal.values() if v > 0)
    demand = -sum(v for v in bal.values() if v < 0)
    ref_shown = None
    if ref is not None:
        ref_bal = balance(ref, p["bus_carrier"])
        ref_shown = {c: v for c, v in ref_bal.items() if abs(v) >= p["min_twh"]}

    cols = lib.carrier_colors(n, list(shown) + list(ref_shown or {}))
    title = p["title"] or (
        f"Energy balance at '{p['bus_carrier']}' -- {supply:,.1f} TWh/a supplied"
        + (" vs reference" if ref_shown is not None else "")
    )
    fig, pfig, deltas = lib.barh_vs(
        plt,
        shown,
        ref_shown,
        cols,
        "TWh/a  (+ supply / − withdrawal)",  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
        title,
        refs=p["refs"],
    )

    caption = (
        f"Supply {supply:,.1f} vs withdrawal {demand:,.1f} TWh/a at "
        f"'{p['bus_carrier']}' buses; storage/transmission appear on both sides"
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
        "balance_twh": {k: round(v, 3) for k, v in bal.items()},
        "supply_twh": round(supply, 2),
        "withdrawal_twh": round(demand, 2),
    }
    if p["refs"]:
        numbers["references"] = p["refs"]
    if ref_shown is not None:
        numbers["reference_balance_twh"] = {
            k: round(v, 3) for k, v in ref_shown.items()
        }
        numbers["delta_twh"] = deltas

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
