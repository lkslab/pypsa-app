#!/usr/bin/env python
"""emissions: CO2 emitted vs cap, shadow price, split by carrier.

Results card. Two network shapes handled: sector-coupled networks carry
an explicit co2/atmosphere bus (balance read via statistics).
Electricity-only networks get emissions computed from generator dispatch
x carrier co2_emissions / efficiency, the same arithmetic the model's
own constraint uses.

Ported from zygon's plots/emissions.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.emissions --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.plots import lib

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "emissions"
SCHEMA = {
    "min_mt": {
        "type": float,
        "default": 0.01,
        "help": "drop carriers below this MtCO2/a",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
    "refs": lib.refs_schema("MtCO2/a", "carrier"),
}
# a global constraint's shadow price above this reads as binding
_BINDING_MU_EUR_T = 0.5
# emitted within this fraction of the cap also reads as binding (a near-zero
# mu can still mean a barely-slack numerical solve)
_BINDING_CAP_FRACTION = 0.98
# a shadow price below this is solver noise, not a real signal worth reporting
_MU_EPSILON = 1e-6


def from_co2_bus(n: pypsa.Network) -> dict[str, float] | None:
    co2_carriers = [
        c
        for c in n.buses.carrier.unique()
        if "co2" in str(c).lower()
        and "stored" not in str(c).lower()
        and "sequestered" not in str(c).lower()
    ]
    if not co2_carriers:
        return None
    s = n.statistics.energy_balance(bus_carrier=co2_carriers, groupby_time="sum")
    if hasattr(s.index, "names") and "carrier" in (s.index.names or []):
        s = s.groupby(level="carrier").sum()
    return {str(k): float(v) / 1e6 for k, v in s.items() if v > 0}


def from_generators(n: pypsa.Network) -> dict[str, float]:
    if "co2_emissions" not in n.carriers:
        return {}
    w = n.snapshot_weightings.objective
    out: dict[str, float] = {}
    for name, g in n.generators.iterrows():
        rate = float(n.carriers.co2_emissions.get(g.carrier, 0.0) or 0.0)
        if rate == 0.0 or name not in n.generators_t.p.columns:
            continue
        mwh = float((n.generators_t.p[name] * w).sum())
        eff = float(g.get("efficiency", 1.0) or 1.0)
        out[g.carrier] = out.get(g.carrier, 0.0) + mwh / eff * rate / 1e6
    return out


def by_carrier_mt(n: pypsa.Network) -> tuple[dict[str, float], str]:
    """({carrier: MtCO2/a}, method), the co2 bus when the network has
    one, else generator dispatch x carrier co2_emissions."""
    out = from_co2_bus(n)
    if out is None:
        return from_generators(n), "generator dispatch x carrier co2_emissions"
    return out, "co2-bus balance"


def co2_constraint(n: pypsa.Network) -> tuple[float | None, float | None]:
    """(cap tCO2, shadow price EUR/t) from the network's CO2 global
    constraint, or (None, None)."""
    gc = n.global_constraints
    co2_rows = [i for i in gc.index if "co2" in str(i).lower()] if not gc.empty else []
    if not co2_rows:
        return None, None
    cap = float(gc.loc[co2_rows[0], "constant"])
    return cap, (float(gc.loc[co2_rows[0], "mu"]) if "mu" in gc else None)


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

    by_carrier, method = by_carrier_mt(n)
    emitted = sum(by_carrier.values())

    cap, mu = co2_constraint(n)
    binding = (mu is not None and abs(mu) > _BINDING_MU_EUR_T) or (
        cap is not None and cap > 0 and emitted * 1e6 >= _BINDING_CAP_FRACTION * cap
    )

    shown = {
        c: v
        for c, v in sorted(by_carrier.items(), key=lambda kv: -kv[1])
        if v >= p["min_mt"]
    }
    ref_shown = None
    if ref is not None:
        rby, _method = by_carrier_mt(ref)
        ref_shown = {c: v for c, v in rby.items() if v >= p["min_mt"]}

    cols = lib.carrier_colors(n, list(shown) + list(ref_shown or {}))
    head = f"CO2 emitted {emitted:,.2f} Mt"
    if cap is not None:
        state = "binding" if binding else "not binding"
        head += f" · cap {cap / 1e6:,.2f} Mt ({state})"
    if mu is not None and abs(mu) > _MU_EPSILON:
        head += f" · shadow price {abs(mu):,.1f} EUR/t"
    if ref_shown is not None:
        head += " · vs reference"
    fig, pfig, deltas = lib.barh_vs(
        plt,
        shown,
        ref_shown,
        cols,
        "MtCO2/a",
        p["title"] or head,
        fmt="{:,.2f}",
        refs=p["refs"],
    )

    caption = (
        f"By-carrier split via {method}"
        + (
            "; ticks = reference, signed labels = delta"
            if ref_shown is not None
            else ""
        )
        + ". "
        + (
            "Cap units follow the network's constraint (weekly-window runs "
            "carry week-scaled caps). "
            if cap is not None
            else ""
        )
        + f"{lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "emitted_mt": round(emitted, 4),
        "by_carrier_mt": {k: round(v, 4) for k, v in by_carrier.items()},
        "cap_t": cap,
        "shadow_price_eur_t": mu,
        "binding": bool(binding),
        "method": method,
    }
    if p["refs"]:
        numbers["references"] = p["refs"]
    if ref_shown is not None:
        numbers["reference_by_carrier_mt"] = {
            k: round(v, 4) for k, v in ref_shown.items()
        }
        numbers["reference_emitted_mt"] = round(sum(ref_shown.values()), 4)
        numbers["delta_mt"] = deltas

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
