#!/usr/bin/env python
"""merit_order: the supply stack at one moment, who sets the price.

Results card: every supply unit at the selected transmission nodes,
sorted by marginal cost ascending, block width = capacity available at
the snapshot (GW), block color = carrier, with a dashed line at the
nodes' electricity load in that hour. Where the line cuts the stack is
the price-setting unit, everything right of it is headroom. Generators
and storage units are read directly, sector-coupled networks deliver
thermal power through links, costed at (marginal_cost + fuel-bus
dual)/efficiency, the short-run cost of a MWh of electricity. `nodes`
restricts the curve to a judgement-picked subset (one country, one
region), imports/exports across the subset boundary are not part of the
curve. Renders honestly on unsolved networks: nameplate p_nom, zero fuel
price, no nodal-price cross-check.

Ported from zygon's plots/merit_order.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.merit_order --network NC \
        --source '{"kind": "network"}' \
        --params '{"nodes": "GB0 0,GB0 1"}' --outdir DIR
"""

from __future__ import annotations

import difflib
import sys
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa

PLOT_ID = "merit_order"
SCHEMA = {
    "snapshot": {
        "type": str,
        "default": "",
        "help": "timestamp matched by prefix against n.snapshots "
        '("2013-12-10" = first match that day); "" = the peak-load '
        "snapshot of the selected nodes",
    },
    "nodes": {
        "type": str,
        "default": "",
        "help": "comma-separated transmission-node names (exact match) "
        'restricting supply and load to those nodes; "" = the whole network',
    },
    "available": {
        "type": bool,
        "default": True,
        "help": "derate each unit to its availability at the snapshot "
        "(p_nom_opt x p_max_pu(t); links x efficiency); false = nameplate p_nom_opt",
    },
    "ymax": {
        "type": float,
        "default": 0.0,
        "help": "clip the cost axis at this EUR/MWh (0 = auto); off-scale "
        "units are counted in the caption",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

# solved eur carries uW-scale p_nom_opt dust (CCGT ~5e-8 MW): below 1 MW is
# numerical residue, not a unit
MIN_CAP_GW = 1e-3
# near-zero-cost blocks (the whole renewable shoulder) form the no-marginal-
# cost band: minimum display height, centered on the x-axis so the band
# visibly MEANS zero. Display only, the numbers keep the true costs
FLOOR = 2.0
_SAMPLE_NODES = 10
# a link port at/below this efficiency is power-CONSUMING (pipeline
# compressors), never the electricity-delivering side read here
_MIN_OUTPUT_EFFICIENCY = 0.0
_NEAR_LOAD = 1e-9

NodePick = tuple[set[str], dict[str, str], str | list[str]]


def pick_nodes(n: pypsa.Network, param: str, *, strict: bool = True) -> NodePick | None:
    """(node_set, to_node, scope), scope is "all" or the requested list.
    strict errors with near-misses, strict=False returns None on any miss
    (the reference-network path, where a mismatch downgrades, not aborts)."""
    nodes, to_node = lib.transmission_nodes(n)
    if not param:
        return set(nodes.index), to_node, "all"
    want = [s.strip() for s in param.split(",") if s.strip()]
    bad = [w for w in want if w not in nodes.index]
    if bad:
        if not strict:
            return None
        hints = []
        for w in bad:
            close = difflib.get_close_matches(w, list(nodes.index), n=3)
            hint = f" (did you mean {', '.join(close)}?)" if close else ""
            hints.append(f"'{w}'" + hint)
        sample = ", ".join(sorted(nodes.index)[:_SAMPLE_NODES])
        sys.exit(
            f"error: unknown node(s) {'; '.join(hints)}. Nodes are exact "
            f"transmission-bus names, e.g.: {sample}"
            + (" ..." if len(nodes.index) > _SAMPLE_NODES else "")
        )
    return set(want), to_node, want


def node_load(
    n: pypsa.Network, node_set: set[str], to_node: dict[str, str]
) -> pd.Series:
    """Electricity load at the selected nodes, MW per snapshot: loads whose
    bus rolls up (via `location`) to a selected transmission node, static
    p_set scalars and dynamic p_set columns alike (sector networks carry
    both). Heat/H2/... loads sit on non-electricity buses and drop out."""
    dyn = n.loads_t.p_set
    total = pd.Series(0.0, index=n.snapshots)
    for name in n.loads.index:
        if to_node.get(n.loads.loc[name, "bus"]) not in node_set:
            continue
        if name in dyn.columns:
            total = total + dyn[name]
        else:
            total = total + float(n.loads.loc[name, "p_set"])
    return total


def pick_snapshot(n: pypsa.Network, param: str, load: pd.Series) -> Any:
    if param:
        hits = [s for s in n.snapshots if str(s).startswith(param)]
        if not hits:
            sys.exit(
                f"error: no snapshot matches '{param}' -- the network spans "
                f"{n.snapshots[0]} .. {n.snapshots[-1]} ({len(n.snapshots)} snapshots)"
            )
        return hits[0]
    return load.idxmax()


def _cap_col(df: pd.DataFrame) -> str:
    """The fleet pattern: p_nom_opt when solved, p_nom otherwise. A
    prepared network's all-zero p_nom_opt column also falls back."""
    if (
        "p_nom_opt" in df
        and df["p_nom_opt"].notna().any()
        and (df["p_nom_opt"].fillna(0.0) > 0).any()
    ):
        return "p_nom_opt"
    return "p_nom"


def supply_curve(
    n: pypsa.Network,
    node_set: set[str],
    to_node: dict[str, str],
    snap: Any,
    *,
    available: bool,
) -> pd.DataFrame:
    """One row per supply unit at the selected nodes: (name, carrier,
    cap_gw, cost_eur_mwh), sorted by cost ascending (stable, so pins are
    deterministic). Generators + storage units on electricity buses, plus
    power-delivering links (thermal plants in sector networks) at their
    elec output port. The fleet reading's exclusions apply (pseudo-
    generators, distribution/charger/v2g/heat-pump links)."""

    def dyn_at(tdf: pd.DataFrame, name: str, static: float) -> float:
        if name in tdf.columns:
            v = tdf[name].loc[snap]
            if pd.notna(v):
                return float(v)
        return float(static) if pd.notna(static) else 1.0

    rows = []
    for comp in ("generators", "storage_units"):
        df = getattr(n, comp)
        if df.empty or "bus" not in df:
            continue
        tdf = getattr(n, comp + "_t")
        col = _cap_col(df)
        at_node = df.bus.map(to_node.get).isin(node_set)
        keep = df[at_node & ~df.carrier.isin(lib.PSEUDO_CARRIERS)]
        for name, row in keep.iterrows():
            cap = float(row[col])
            if available:
                cap *= dyn_at(tdf.p_max_pu, name, row.get("p_max_pu", 1.0))
            cost = dyn_at(tdf.marginal_cost, name, row.get("marginal_cost", 0.0))
            rows.append((name, row["carrier"], cap / 1e3, cost))

    lk = n.links
    if not lk.empty:
        mp = n.buses_t.marginal_price
        col = _cap_col(lk)
        ports = [c[3:] for c in lk.columns if c.startswith("bus") and c != "bus0"]
        for name, row in lk.iterrows():
            carrier = row.get("carrier") or "link"
            if lib.fleet_link_excluded(carrier):
                continue
            for i in ports:
                bus = row.get(f"bus{i}")
                if to_node.get(bus) not in node_set:
                    continue
                eff = row.get("efficiency" if i == "1" else f"efficiency{i}")
                eff = float(eff) if eff is not None and pd.notna(eff) else 1.0
                if eff <= _MIN_OUTPUT_EFFICIENCY:
                    continue  # elec-consuming port (pipeline compression)
                cap = float(row[col]) * eff
                if available:
                    cap *= dyn_at(n.links_t.p_max_pu, name, row.get("p_max_pu", 1.0))
                fuel = 0.0
                if not mp.empty and row["bus0"] in mp.columns:
                    v = mp.loc[snap, row["bus0"]]
                    fuel = float(v) if pd.notna(v) else 0.0
                cost = (float(row.get("marginal_cost", 0.0)) + fuel) / eff
                rows.append((name, carrier, cap / 1e3, cost))

    curve = pd.DataFrame(rows, columns=["name", "carrier", "cap_gw", "cost_eur_mwh"])
    curve = curve[curve.cap_gw >= MIN_CAP_GW]
    return curve.sort_values("cost_eur_mwh", kind="mergesort").reset_index(drop=True)


def clearing_unit(curve: pd.DataFrame, load_gw: float) -> dict[str, Any] | None:
    """The first unit at which the cumulative stack covers the load, the
    price setter. None when the load exceeds the whole stack."""
    cum = curve.cap_gw.cumsum()
    hit = cum[cum >= load_gw - _NEAR_LOAD]
    if hit.empty:
        return None
    row = curve.loc[hit.index[0]]
    return {
        "carrier": str(row["carrier"]),
        "cost_eur_mwh": round(float(row["cost_eur_mwh"]), 1),
    }


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's merit_order main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    picked = pick_nodes(n, p["nodes"])
    if picked is None:
        # unreachable: strict=True (the default here) always resolves or exits
        sys.exit("error: no nodes selected")
    node_set, to_node, scope = picked
    load = node_load(n, node_set, to_node)
    if float(load.abs().max()) <= 0:
        sys.exit(
            "error: no electricity load at the selected nodes -- nothing "
            "to draw the load line against"
        )
    snap = pick_snapshot(n, p["snapshot"], load)
    load_gw = float(load.loc[snap]) / 1e3
    curve = supply_curve(n, node_set, to_node, snap, available=p["available"])
    if curve.empty:
        sys.exit(
            "error: no supply units at the selected nodes (after the "
            f"{MIN_CAP_GW * 1e3:.0f} MW floor) -- nothing to stack"
        )

    ref_curve, ref_load_gw = None, None
    if ref is not None:
        ref_picked = pick_nodes(ref, p["nodes"], strict=False)
        if ref_picked is None or snap not in ref.snapshots:
            print(  # noqa: T201 (the card contract's stderr note for a downgraded reference curve)
                "reference: nodes or snapshot not present in the reference "
                "network -- reference curve skipped",
                file=sys.stderr,
            )
        else:
            rset, rto, _rscope = ref_picked
            ref_load_gw = float(node_load(ref, rset, rto).loc[snap]) / 1e3
            ref_curve = supply_curve(ref, rset, rto, snap, available=p["available"])

    colors = lib.carrier_colors(n, set(curve.carrier))
    caps = curve.cap_gw.to_numpy()
    costs = curve.cost_eur_mwh.to_numpy()
    edges = np.concatenate([[0.0], caps.cumsum()])[:-1]

    floored = costs < FLOOR
    shown = np.where(floored, FLOOR, costs)
    base = np.where(floored, -FLOOR / 2, 0.0)

    fig, ax = plt.subplots()
    ax.bar(
        edges,
        shown,
        width=caps,
        bottom=base,
        align="edge",
        color=[colors[c] for c in curve.carrier],
        edgecolor=house_style.THEME["bg"],
        linewidth=0.4,
        zorder=3,
    )
    note_txt = ""
    if floored.any():
        # sorted ascending, so the band is a prefix of the stack
        span_gw = float(caps[floored].sum())
        fmax = float(costs[floored].max())
        note_txt = (
            "no-marginal-cost band"
            if fmax < 0.5  # noqa: PLR2004 (ported near-zero threshold from zygon's merit_order)
            else f"near-zero marginal cost band (< {FLOOR:g} EUR/MWh)"
        )
        note_bbox = {
            "facecolor": house_style.THEME["bg"],
            "edgecolor": "none",
            "alpha": 0.8,
            "pad": 1.5,
        }
        ax.annotate(
            note_txt,
            (span_gw / 2, FLOOR / 2),
            xytext=(0, 4),
            textcoords="offset points",
            ha="center",
            va="bottom",
            color=house_style.THEME["soft"],
            fontsize=9,
            zorder=4.5,
            bbox=note_bbox,
        )
    ax.axvline(load_gw, ls="--", lw=1.5, color=house_style.THEME["ink"], zorder=4)
    total_gw = float(caps.sum())
    lo_frac = 0.6
    ha = "left" if load_gw < lo_frac * total_gw else "right"
    ax.annotate(
        f"load {load_gw:,.1f} GW",
        (load_gw, 0.97),
        xycoords=("data", "axes fraction"),
        xytext=(5 if ha == "left" else -5, 0),
        textcoords="offset points",
        ha=ha,
        va="top",
        color=house_style.THEME["ink"],
        fontsize=9.5,
        fontweight=600,
    )
    if ref_curve is not None and not ref_curve.empty:
        rcum = ref_curve.cap_gw.cumsum().to_numpy()
        # the reference outline follows the same convention: its band tops
        # out at the centered band's upper edge
        ref_costs = ref_curve.cost_eur_mwh.to_numpy()
        rcost = np.where(ref_costs < FLOOR, FLOOR / 2, ref_costs)
        ax.step(
            np.concatenate([[0.0], rcum]),
            np.concatenate([rcost, rcost[-1:]]),
            where="post",
            color=house_style.THEME["reference"],
            lw=1.3,
            zorder=5,
        )

    seen = list(dict.fromkeys(curve.carrier))
    handles: list[Patch | Line2D] = [
        Patch(facecolor=colors[c], label=house_style.label_for(c)) for c in seen
    ]
    if ref_curve is not None and not ref_curve.empty:
        handles.append(
            Line2D(
                [], [], color=house_style.THEME["reference"], lw=1.3, label="reference"
            )
        )
    ax.legend(handles=handles, fontsize=9)
    ax.set_xlabel("cumulative available capacity (GW)")
    ax.set_ylabel("EUR/MWh")
    n_clip = 0
    if p["ymax"] > 0:
        ax.set_ylim(top=p["ymax"])
        n_clip = int((costs > p["ymax"]).sum())
    snap_str = str(snap)
    scope_txt = "all nodes" if scope == "all" else ", ".join(scope)
    ax.set_title(p["title"] or f"Merit order, {snap_str}", loc="left")

    go = lib.try_plotly()
    pfig = None
    if go:
        centers = edges + caps / 2
        hovertext = [
            f"{house_style.label_for(c)} · {w:,.2f} GW · {v:,.1f} EUR/MWh"
            for c, w, v in zip(curve.carrier, caps, costs, strict=True)
        ]
        pfig = go.Figure(
            go.Bar(
                x=centers,
                y=shown,
                base=base,
                width=caps,
                marker_color=[colors[c] for c in curve.carrier],
                marker_line={"color": house_style.THEME["bg"], "width": 0.4},
                hovertext=hovertext,
                hoverinfo="text",
                showlegend=False,
            )
        )
        if ref_curve is not None and not ref_curve.empty:
            rcum = ref_curve.cap_gw.cumsum().to_numpy()
            rcost = np.where(
                ref_curve.cost_eur_mwh.to_numpy() < FLOOR,
                FLOOR / 2,
                ref_curve.cost_eur_mwh.to_numpy(),
            )
            pfig.add_trace(
                go.Scatter(
                    x=np.concatenate([[0.0], rcum]),
                    y=np.concatenate([rcost, rcost[-1:]]),
                    mode="lines",
                    line={
                        "color": house_style.THEME["reference"],
                        "width": 1.3,
                        "shape": "hv",
                    },
                    name="reference",
                )
            )
        if floored.any():
            note_font = {"color": house_style.THEME["soft"], "size": 10}
            pfig.add_annotation(
                x=float(caps[floored].sum()) / 2,
                y=FLOOR / 2,
                text=note_txt,
                showarrow=False,
                yshift=8,
                font=note_font,
            )
        pfig.add_shape(
            type="line",
            x0=load_gw,
            x1=load_gw,
            yref="paper",
            y0=0,
            y1=1,
            line={"color": house_style.THEME["ink"], "dash": "dash", "width": 1.5},
        )
        load_font = {"color": house_style.THEME["ink"], "size": 10}
        pfig.add_annotation(
            x=load_gw,
            yref="paper",
            y=1.0,
            text=f"load {load_gw:,.1f} GW",
            showarrow=False,
            yshift=6,
            font=load_font,
        )
        pfig.update_layout(
            template="plotly_white",
            title=p["title"] or f"Merit order, {snap_str}",
            xaxis_title="cumulative available capacity (GW)",
            yaxis_title="EUR/MWh",
        )
        if p["ymax"] > 0:
            pfig.update_yaxes(range=[float(min(0.0, costs.min())), p["ymax"]])

    clearing = clearing_unit(curve, load_gw)
    mp = n.buses_t.marginal_price
    nodal_cols = (
        [b for b in sorted(node_set) if b in mp.columns] if not mp.empty else []
    )
    mean_price = float(mp.loc[snap, nodal_cols].mean()) if nodal_cols else None

    by_c = curve.groupby("carrier", sort=False)
    avail_by_c = by_c.cap_gw.sum().sort_values(ascending=False)
    wcost = {
        c: float((g.cap_gw * g.cost_eur_mwh).sum() / g.cap_gw.sum()) for c, g in by_c
    }

    pick_txt = (
        f"requested '{p['snapshot']}'"
        if p["snapshot"]
        else "the selected nodes' peak-load hour"
    )
    clr_txt = (
        f"the stack covers it at {house_style.label_for(clearing['carrier'])} "
        f"({clearing['cost_eur_mwh']:,.1f} EUR/MWh)"
        if clearing
        else "the load exceeds the whole stack"
    )
    caption = (
        f"Merit order at {snap_str} ({pick_txt}), {scope_txt}: {total_gw:,.1f} "
        f"GW of supply against a {load_gw:,.1f} GW load -- {clr_txt}"
        + (
            f"; the solved mean nodal price there is {mean_price:,.1f} EUR/MWh"
            if mean_price is not None
            else ""
        )
        + ". "
        + (
            "Capacities derated to snapshot availability (p_max_pu; links "
            "at their electricity port x efficiency). "
            if p["available"]
            else "Nameplate capacities, not derated to the snapshot. "
        )
        + "Fuel-fed links are costed at (marginal cost + fuel-bus "
        "price)/efficiency; multi-output plants carry their full fuel "
        "cost on the electricity port. Storage units are energy-"
        "constrained but shown at power capacity."
        + (
            f" Units under {FLOOR:g} EUR/MWh form the no-marginal-cost band "
            "centered on the x-axis, drawn at a minimum height for "
            "visibility; their true (≈ zero) cost is unchanged in the numbers."
            if floored.any()
            else ""
        )
        + (
            " Imports/exports across the subset boundary are not part of the curve."
            if scope != "all"
            else ""
        )
        + (
            f" {n_clip} unit(s) above the {p['ymax']:,.0f} EUR/MWh clip "
            f"(max {costs.max():,.1f})."
            if n_clip
            else ""
        )
        + f" {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, object] = {
        "snapshot": snap.isoformat() if hasattr(snap, "isoformat") else str(snap),
        "nodes": scope,
        "node_count": len(node_set),
        "load_gw": round(load_gw, 2),
        "available_gw_total": round(total_gw, 2),
        "available_gw_by_carrier": {
            c: round(float(v), 2) for c, v in avail_by_c.items()
        },
        "marginal_cost_eur_mwh_by_carrier": {
            c: round(wcost[c], 1) for c in avail_by_c.index
        },
        "clearing": clearing,
    }
    if mean_price is not None:
        numbers["mean_nodal_price_eur_mwh"] = round(mean_price, 1)
    if ref_curve is not None:
        numbers["reference_load_gw"] = (
            round(ref_load_gw, 2) if ref_load_gw is not None else None
        )
        numbers["reference_available_gw_total"] = round(
            float(ref_curve.cap_gw.sum()), 2
        )
        numbers["reference_clearing"] = clearing_unit(ref_curve, ref_load_gw or 0.0)

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
