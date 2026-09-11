#!/usr/bin/env python
"""assumptions: techno-economics the optimiser actually sees.

Validation card (enderpearl block 05), read from the NETWORK (not the costs
csv), so it shows the numbers after every config override. Two rows:
renewables on top (annualised capex + capacity-factor range, no marginal
cost, theirs is ~0), and below the thermal side: fuel costs (EUR/MWh
thermal), plant & storage capex, and conversion efficiency. Unit discipline:
link-implemented plants (OCGT/CCGT/CHP/...) carry capital_cost per kW of
fuel INPUT, here everything is converted to per-kW ELECTRIC OUTPUT
(capex / efficiency), so generator- and link-implemented plants read on one
scale. Fuel costs come from the fuel-supply buses where the model has them
(sector-coupled), else implied as plant marginal cost x efficiency
(power-only). Load-shedding pseudo-capacity is always excluded. A network
renders against --reference automatically (tick marks), a delta here
means the bundle changed signed-off economics.

Ported from zygon's plots/assumptions.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.assumptions --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa
    from matplotlib.axes import Axes

PLOT_ID = "assumptions"
SCHEMA = {
    "top": {
        "type": int,
        "default": 14,
        "help": "carriers to show per row, by installed capacity",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

EXCLUDE = lib.PSEUDO_CARRIERS

# a link port below this efficiency is power-CONSUMING (pipeline
# compressors), not the electric output side read here
_MIN_OUTPUT_EFFICIENCY = 0.05
# a fuel-supply generator's marginal cost above this reads as a real fuel
# price rather than solver noise near zero
_MIN_FUEL_PRICE = 0.1

Renewable = dict[str, float]
Plant = dict[str, Any]
Rows = dict[str, dict[str, Any]]


def _wavg(g: pd.DataFrame, w: pd.Series, col: str) -> float:
    tot = float(w.sum())
    return float((g[col] * w).sum() / tot) if tot > 0 else float(g[col].mean())


def _cap_col(df: pd.DataFrame) -> pd.Series:
    return (
        df.p_nom_opt if "p_nom_opt" in df and df.p_nom_opt.notna().any() else df.p_nom
    )


def read_rows(net: pypsa.Network) -> Rows:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's assumptions read_rows)
    """{"renewables": {carrier: {...}}, "plants": {...}, "fuels": {...}}.
    renewables = elec-bus generators with a p_max_pu feed-in series,
    plants = dispatchable generators + storage units + power-delivering
    links (capex in OUTPUT units), fuels = EUR/MWh thermal."""
    elec = lib.elec_buses(net)
    wgt = net.snapshot_weightings.objective
    gen = net.generators[~net.generators.carrier.isin(EXCLUDE)]
    pmp = net.generators_t.p_max_pu

    ren: dict[str, Renewable] = {}
    plants: dict[str, Plant] = {}
    fuels: dict[str, float] = {}

    for carrier, g in gen[gen.bus.isin(elec)].groupby("carrier"):
        w = _cap_col(g)
        cols = [c for c in g.index if c in pmp.columns]
        if cols:
            cf = pmp[cols].multiply(wgt, axis=0).sum() / wgt.sum()
            ren[carrier] = {
                "p_nom_gw": round(float(w.sum()) / 1e3, 3),
                "capex_eur_per_kw_a": round(_wavg(g, w, "capital_cost") / 1e3, 2),
                "cf_min": round(float(cf.min()), 3),
                "cf_max": round(float(cf.max()), 3),
            }
        else:
            eff = _wavg(g, w, "efficiency") if "efficiency" in g else 1.0
            plants[carrier] = {
                "kind": "generator",
                "p_nom_gw": round(float(w.sum()) / 1e3, 3),
                # generator capital_cost is already per MW electric
                "capex_eur_per_kw_a": round(_wavg(g, w, "capital_cost") / 1e3, 2),
                "efficiency": round(eff, 3),
            }
            mc = _wavg(g, w, "marginal_cost")
            if mc > 1.0:
                # power-only networks: the fuel price the marginal cost
                # implies, back-converted to thermal units
                fuels[carrier] = round(mc * eff, 2)

    su = net.storage_units
    if not su.empty:
        keep_su = su[su.bus.isin(elec) & ~su.carrier.isin(EXCLUDE)]
        for carrier, g in keep_su.groupby("carrier"):
            w = _cap_col(g)
            ed = _wavg(g, w, "efficiency_dispatch")
            es = _wavg(g, w, "efficiency_store")
            plants[carrier] = {
                "kind": "storage",
                "p_nom_gw": round(float(w.sum()) / 1e3, 3),
                "capex_eur_per_kw_a": round(_wavg(g, w, "capital_cost") / 1e3, 2),
                # round-trip where the unit charges, inflow-driven hydro
                # only ever dispatches
                "efficiency": round(ed * es if es > 0 else ed, 3),
            }

    lk = net.links
    if not lk.empty and "carrier" in lk:
        col = (
            "p_nom_opt"
            if "p_nom_opt" in lk and lk["p_nom_opt"].notna().any()
            else "p_nom"
        )
        ports = [c[3:] for c in lk.columns if c.startswith("bus") and c != "bus0"]
        agg: dict[str, dict[str, Any]] = {}
        for _name, row in lk.iterrows():
            if lib.fleet_link_excluded(row.carrier):
                continue
            for i in ports:
                if row.get(f"bus{i}") not in elec:
                    continue
                eff = row.get("efficiency" if i == "1" else f"efficiency{i}")
                eff = float(eff) if eff is not None and not pd.isna(eff) else 1.0
                if eff <= _MIN_OUTPUT_EFFICIENCY:
                    continue  # power-CONSUMING port (pipeline compressors)
                a = agg.setdefault(
                    row.carrier, {"pn": 0.0, "out": 0.0, "cost": 0.0, "unw": []}
                )
                pn = float(row[col])
                a["pn"] += pn
                a["out"] += pn * eff
                a["cost"] += float(row.capital_cost) * pn
                a["unw"].append((float(row.capital_cost) / eff, eff))
        for carrier, a in agg.items():
            if a["out"] > 0:
                capex_out, eff = a["cost"] / a["out"], a["out"] / a["pn"]
            else:  # extendable but unbuilt: unweighted mean
                capex_out = sum(c for c, _ in a["unw"]) / len(a["unw"])
                eff = sum(e for _, e in a["unw"]) / len(a["unw"])
            plants[carrier] = {
                "kind": "link",
                "p_nom_gw": round(a["out"] / 1e3, 3),
                # capital_cost per MW INPUT / efficiency -> per MW OUTPUT
                "capex_eur_per_kw_a": round(capex_out / 1e3, 2),
                "efficiency": round(eff, 3),
            }

    # fuel-supply generators on fuel buses (sector-coupled): marginal_cost
    # IS the fuel price in EUR/MWh thermal. Heat buses carry vent/solar-
    # thermal pseudo-generators, not fuels, skipped.
    off = gen[~gen.bus.isin(elec)]
    for carrier, g in off.groupby("carrier"):
        if any(c in pmp.columns for c in g.index):
            continue
        bus_carriers = net.buses.loc[g.bus, "carrier"].astype(str)
        if bus_carriers.str.contains("heat").any():
            continue
        mc = _wavg(g, _cap_col(g), "marginal_cost")
        if mc > _MIN_FUEL_PRICE:
            fuels[carrier] = round(mc, 2)  # true price beats implied

    return {"renewables": ren, "plants": plants, "fuels": fuels}


def _panel(  # noqa: PLR0913 (ported verbatim from zygon's assumptions panel helper)
    ax: Axes,
    names: list[str],
    get: Any,
    ref_get: Any,
    cols: dict[str, str],
    label: str,
    fmt: str = "{:,.0f}",
    *,
    ticks: bool = True,
) -> None:
    y = list(range(len(names)))[::-1]
    vals = [get(c) or 0.0 for c in names]
    ax.barh(y, vals, height=0.52, color=[cols[c] for c in names], zorder=3)
    if ref_get is not None:
        rvals = [ref_get(c) or 0.0 for c in names]
        ax.scatter(
            rvals,
            y,
            marker="|",
            s=180,
            color=house_style.THEME["reference"],
            linewidth=2.0,
            zorder=4,
        )
        for yi, v, rv in zip(y, vals, rvals, strict=True):
            if abs(v - rv) > max(abs(v), abs(rv), 1e-9) * 0.005:
                ax.text(
                    max(v, rv),
                    yi,
                    " " + f"{v - rv:+,.1f}",
                    va="center",
                    fontsize=8,
                    color=house_style.THEME["delta"],
                )
    else:
        for yi, v in zip(y, vals, strict=True):
            if v:
                ax.text(
                    v,
                    yi,
                    " " + fmt.format(v),
                    va="center",
                    fontsize=8.5,
                    color=house_style.THEME["ink"],
                    fontweight=600,
                )
    ax.set_yticks(y)
    ax.set_yticklabels(
        [house_style.label_for(c) for c in names] if ticks else [""] * len(names),
        fontsize=9,
    )
    ax.axvline(0, color=house_style.THEME["zero"], lw=1.4, zorder=5)
    ax.set_xlabel(label)
    ax.margins(x=0.18)


def main() -> None:  # noqa: PLR0915 (ported verbatim from zygon's assumptions main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    rows = read_rows(n)
    ref_rows = read_rows(ref) if ref is not None else None

    top = p["top"]
    ren = dict(
        sorted(rows["renewables"].items(), key=lambda kv: -kv[1]["p_nom_gw"])[:top]
    )
    plants = dict(
        sorted(rows["plants"].items(), key=lambda kv: -kv[1]["p_nom_gw"])[:top]
    )
    fuels = dict(sorted(rows["fuels"].items(), key=lambda kv: -kv[1])[:top])
    cols = lib.carrier_colors(n, list(ren) + list(plants) + list(fuels))

    k1, k2 = max(len(ren), 1), max(len(plants), len(fuels), 1)
    fig = plt.figure(figsize=(12.5, 0.42 * (k1 + k2) + 2.8))
    gs = fig.add_gridspec(
        2, 6, height_ratios=(k1 + 1.5, k2 + 1.5), hspace=0.45, wspace=0.9
    )
    ax_rc = fig.add_subplot(gs[0, 0:3])
    ax_cf = fig.add_subplot(gs[0, 3:6])
    ax_fu = fig.add_subplot(gs[1, 0:2])
    ax_pc = fig.add_subplot(gs[1, 2:4])
    ax_ef = fig.add_subplot(gs[1, 4:6])

    def getter(section: str, key: str) -> tuple[Any, Any]:
        def get(c: str) -> float | None:
            return (rows[section].get(c) or {}).get(key)

        def ref_get(c: str) -> float | None:
            return (ref_rows[section].get(c) or {}).get(key) if ref_rows else None

        return get, (ref_get if ref_rows is not None else None)

    g, rg = getter("renewables", "capex_eur_per_kw_a")
    _panel(ax_rc, list(ren), g, rg, cols, "capex EUR/kW/a — renewables")

    y = list(range(len(ren)))[::-1]
    for yi, c in zip(y, ren, strict=True):
        lo, hi = ren[c].get("cf_min"), ren[c].get("cf_max")
        if lo is not None:
            ax_cf.plot([lo, hi], [yi, yi], lw=5, color=cols[c], solid_capstyle="round")
            ax_cf.text(
                hi,
                yi,
                f" {lo:.2f}-{hi:.2f}",
                va="center",
                fontsize=8.5,
                color=house_style.THEME["ink"],
            )
    ax_cf.set_yticks(y)
    ax_cf.set_yticklabels([""] * len(y))
    ax_cf.set_ylim(-0.6, max(len(ren) - 0.4, 0.6))
    ax_cf.set_xlim(0, 1)
    ax_cf.set_xlabel("capacity factor range — renewables")

    def fuel_get(c: str) -> float | None:
        return rows["fuels"].get(c)

    def ref_fuel_get(c: str) -> float | None:
        return ref_rows["fuels"].get(c) if ref_rows else None

    _panel(
        ax_fu,
        list(fuels),
        fuel_get,
        ref_fuel_get if ref_rows is not None else None,
        cols,
        "fuel cost EUR/MWh (thermal)",
        "{:,.1f}",
    )

    g, rg = getter("plants", "capex_eur_per_kw_a")
    _panel(ax_pc, list(plants), g, rg, cols, "capex EUR/kW/a (electric output)")
    g, rg = getter("plants", "efficiency")
    _panel(
        ax_ef,
        list(plants),
        g,
        rg,
        cols,
        "efficiency (output/input)",
        "{:.2f}",
        ticks=False,
    )
    ax_ef.set_xlim(0, 1.15)

    title = p["title"] or (
        "Techno-economic assumptions as the optimiser sees them"
        + (" — ticks = reference" if ref_rows is not None else "")
    )
    lib.suptitle(fig, title)

    # fuels read from fuel-supply buses where the model has them, when every
    # fuel entry is a plant carrier, they were implied (power-only network)
    implied = bool(fuels) and all(c in rows["plants"] for c in fuels)
    caption = (
        "top: renewables (annualised capex, capacity-factor range); "
        "bottom: fuel costs, plant & storage capex, conversion efficiency. "
        "Link-implemented plants converted to per-kW ELECTRIC OUTPUT (capex "
        "/ efficiency); fuel costs per MWh thermal"
        + (
            " (implied as plant marginal cost x efficiency — the model "
            "carries no fuel buses)"
            if implied
            else ""
        )
        + "; storage efficiency is round-trip; load shedding excluded"
        + (
            "; ticks = reference values, signed labels = delta (a delta here "
            "means the bundle changed signed-off economics)"
            if ref_rows is not None
            else ""
        )
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."
    numbers: dict[str, object] = {
        "assumptions": {"renewables": ren, "plants": plants, "fuels": fuels}
    }
    if ref_rows is not None:
        numbers["reference_assumptions"] = ref_rows

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
