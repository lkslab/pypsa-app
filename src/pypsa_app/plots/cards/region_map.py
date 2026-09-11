#!/usr/bin/env python
"""region_map: one quantity per model region, as a choropleth.

Results card (third map: network_map = where capacity sits, flow_map =
what moved, region_map = what a quantity looks like per region): the
model's own onshore regions filled by a sequential ramp of the quantity's
semantic family, node dots + value labels on top, colorbar. `quantity`
selects the reading: `price` (snapshot-weighted mean marginal price of
`bus_carrier` buses, rolled onto transmission nodes, the regional
electricity price by default, the regional H2 price on sector networks),
`demand` (annual TWh/a of ALL loads rolled onto their node), `fleet`
(attached fleet GW). The choropleth IS the card: a network whose regions
cannot be matched errors honestly.

Ported from zygon's plots/region_map.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.region_map --network NC \
        --source '{"kind": "network"}' \
        --params '{"quantity": "price", "bus_carrier": "H2"}' --outdir DIR
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from matplotlib import cm
from matplotlib import patheffects as pe
from matplotlib.colors import Normalize

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa
    from matplotlib.axes import Axes
    from matplotlib.colors import LinearSegmentedColormap

    Ring = list[tuple[float, float]]
    Regions = dict[str, list[Ring]]

PLOT_ID = "region_map"
SCHEMA = {
    "quantity": {
        "type": str,
        "default": "price",
        "choices": ["price", "demand", "fleet"],
        "help": "price = mean marginal price of bus_carrier buses "
        "(EUR/MWh); demand = annual TWh/a of all loads at the node; "
        "fleet = attached fleet GW",
    },
    "bus_carrier": {
        "type": str,
        "default": "AC",
        "help": "price only: which buses to price (AC = electricity; "
        "H2/gas/... on sector networks)",
    },
    "optimised": {
        "type": bool,
        "default": True,
        "help": "fleet only: p_nom_opt (solved) vs p_nom",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

FMT = {
    "price": ("EUR/MWh", "{:,.1f}"),
    "demand": ("TWh/a", "{:,.1f}"),
    "fleet": ("GW", "{:,.1f}"),
}


def node_of(net: pypsa.Network, nodes: pd.DataFrame, bus: str) -> str | None:
    if bus in nodes.index:
        return bus
    if "location" in net.buses.columns and bus in net.buses.index:
        loc = net.buses.loc[bus, "location"]
        if loc in nodes.index:
            return str(loc)
    return None


def readings(
    net: pypsa.Network, quantity: str, bus_carrier: str, *, optimised: bool
) -> tuple[pd.DataFrame, dict[str, float]]:
    """(buses frame, {node: value})."""
    nodes, _to_node = lib.transmission_nodes(net)
    buses = nodes.loc[sorted(nodes.index)]
    if quantity == "price":
        mp = net.buses_t.marginal_price
        if mp.empty:
            sys.exit(
                "error: no marginal prices in this network (not solved, or "
                "duals not saved) -- region_map quantity=price needs a "
                "solved network"
            )
        sel = net.buses.index[
            (net.buses.carrier == bus_carrier) & net.buses.index.isin(mp.columns)
        ]
        if not len(sel):
            have = sorted(
                set(net.buses.loc[net.buses.index.isin(mp.columns), "carrier"])
            )
            msg = (
                f"error: no priced '{bus_carrier}' buses in this network -- "
                f"priced bus carriers: {', '.join(have)}"
            )
            sys.exit(msg)
        w = net.snapshot_weightings.objective
        acc: dict[str, list[float]] = {}
        for b in sel:
            node = node_of(net, nodes, b)
            if node is not None:
                val = float((mp[b] * w).sum() / w.sum())
                acc.setdefault(node, []).append(val)
        return buses, {k: sum(v) / len(v) for k, v in acc.items()}
    if quantity == "demand":
        dyn = net.loads_t.p_set
        w = net.snapshot_weightings.objective
        out: dict[str, float] = {}
        for name in net.loads.index:
            node = node_of(net, nodes, net.loads.loc[name, "bus"])
            if node is None:
                continue
            series = (
                dyn[name]
                if name in dyn.columns
                else pd.Series(net.loads.loc[name, "p_set"], index=net.snapshots)
            )
            out[node] = out.get(node, 0.0) + float((series * w).sum()) / 1e6
        return buses, out
    fleet = lib.fleet_gw_by_node(net, optimised=optimised)
    return buses, {b: sum(f.values()) for b, f in fleet.items() if f}


def extent_of(ring_sets: list[Regions | None]) -> tuple[float, float, float, float]:
    rings = [r for rs in ring_sets if rs for rl in rs.values() for r in rl]
    xs = [x for ring in rings for x, _ in ring]
    ys = [y for ring in rings for _, y in ring]
    mx = max(0.5, 0.04 * (max(xs) - min(xs)))
    my = max(0.4, 0.04 * (max(ys) - min(ys)))
    return (min(xs) - mx, max(xs) + mx, min(ys) - my, max(ys) + my)


def draw(  # noqa: PLR0913, PLR0917 (ported verbatim from zygon's region_map draw)
    ax: Axes,
    buses: pd.DataFrame,
    values: dict[str, float],
    extent: tuple[float, float, float, float],
    label: str,
    regions: Regions,
    cmap: LinearSegmentedColormap,
    norm: Normalize,
    fmt: str,
) -> None:
    house_style.draw_basemap(ax, extent)
    house_style.region_fill(ax, regions, values, cmap, norm)
    # the familiar dashed cell outlines on top of the fills: cell structure
    # stays legible even where neighbouring values coincide
    house_style.draw_model_regions(
        ax, [r for rings in regions.values() for r in rings], zorder=1.1
    )
    ax.scatter(
        buses.x,
        buses.y,
        s=16,
        color=house_style.THEME["ink"],
        edgecolor="white",
        linewidth=0.8,
        zorder=3,
    )
    for b in buses.index:
        txt = b if b not in values else f"{b}\n{fmt.format(values[b])}"
        ax.annotate(
            txt,
            (buses.loc[b, "x"], buses.loc[b, "y"]),
            fontsize=7.5,
            ha="center",
            va="bottom",
            xytext=(0, 4),
            textcoords="offset points",
            color=house_style.THEME["ink"],
            zorder=4,
            path_effects=[
                pe.withStroke(linewidth=2.5, foreground=house_style.THEME["bg"])
            ],
        )
    if label:
        ax.set_title(label, fontsize=12, loc="left")


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's region_map main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()
    unit, fmt = FMT[p["quantity"]]

    buses, values = readings(
        n, p["quantity"], p["bus_carrier"], optimised=p["optimised"]
    )
    if not values:
        msg = (
            f"error: no {p['quantity']} values could be attached to transmission nodes"
        )
        if p["quantity"] == "price":
            msg += (
                f" -- '{p['bus_carrier']}' buses exist but carry no location "
                "mapping onto AC nodes"
            )
        sys.exit(msg)
    ref_reading = (
        readings(ref, p["quantity"], p["bus_carrier"], optimised=p["optimised"])
        if ref is not None
        else None
    )
    regions = lib.onshore_regions(args.network, n)
    if not regions:
        sys.exit(
            "error: no onshore regions matched this network's nodes (looked "
            f"for resources/**/regions_onshore*.geojson above {args.network}) "
            "-- the choropleth IS this card; use network_map for a bus-level "
            "view"
        )
    ref_regions: Regions | None = None
    if ref is not None:
        raw_ref = getattr(args, "reference", "none") or "none"
        if raw_ref != "none":
            ref_regions = lib.onshore_regions(Path(raw_ref).resolve(), ref)

    all_vals = list(values.values()) + (
        list(ref_reading[1].values()) if ref_reading else []
    )
    vmin, vmax = min(all_vals), max(all_vals)
    if vmax - vmin < 1e-9:  # noqa: PLR2004 (ported flat-range padding threshold from zygon's region_map)
        pad = max(abs(vmax) * 0.05, 1e-6)
        vmin, vmax = vmin - pad, vmax + pad
    norm = Normalize(vmin=vmin, vmax=vmax)
    if p["quantity"] == "price":
        base = (
            house_style.BASES["elec"]
            if p["bus_carrier"] in ("AC", "DC")
            else house_style.color_for(p["bus_carrier"])
        )
    else:
        base = (
            house_style.BASES["elec"]
            if p["quantity"] == "demand"
            else house_style.BASES["grid"]
        )
    cmap = house_style.region_cmap(base)

    carrier_disp = (
        "electricity"
        if p["bus_carrier"] in ("AC", "DC")
        else house_style.label_for(p["bus_carrier"])
    )
    qty_label = {
        "price": f"mean {carrier_disp} price",
        "demand": "annual demand",
        "fleet": "attached fleet" + ("" if p["optimised"] else " (as-built)"),
    }[p["quantity"]]
    stats = {
        "min": round(min(values.values()), 3),
        "max": round(max(values.values()), 3),
        "mean": round(sum(values.values()) / max(len(values), 1), 3),
    }
    headline = (
        f"{qty_label[0].upper()}{qty_label[1:]} by region — "
        f"{min(values.values()):,.1f} to {max(values.values()):,.1f} {unit}"
    )
    title = p["title"] or (
        headline + (" (left: reference, right: run)" if ref_reading else "")
    )

    sm = cm.ScalarMappable(norm=norm, cmap=cmap)
    if ref_reading is None:
        extent = extent_of([regions])
        fig, ax = plt.subplots(figsize=(8.2, 7))
        draw(ax, buses, values, extent, "", regions, cmap, norm, fmt)
        ax.set_title(title, fontsize=13, wrap=True)
        cb = fig.colorbar(sm, ax=ax, shrink=0.72, pad=0.02)
    else:
        ref_buses, ref_values = ref_reading
        extent = extent_of([regions, ref_regions])
        fig, (axl, axr) = plt.subplots(1, 2, figsize=(13.6, 6.5))
        draw(
            axl,
            ref_buses,
            ref_values,
            extent,
            "reference",
            ref_regions or {},
            cmap,
            norm,
            fmt,
        )
        draw(axr, buses, values, extent, "run", regions, cmap, norm, fmt)
        # colorbar AFTER suptitle's one-shot tight_layout: it steals its
        # space from the settled axes instead of being re-laid-out over them
        lib.suptitle(fig, title)
        cb = fig.colorbar(sm, ax=[axl, axr], shrink=0.72, pad=0.02)
    cb.set_label(f"{qty_label} ({unit})")
    cb.outline.set_visible(False)

    caption = (
        f"{qty_label} per model onshore region"
        + ("; snapshot-weighted time mean per node" if p["quantity"] == "price" else "")
        + (
            "; all loads rolled onto their transmission node"
            if p["quantity"] == "demand"
            else ""
        )
        + "; cells are the regions the model actually sees"
        + ("; reference left, run right, shared color scale" if ref_reading else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, object] = {
        "quantity": p["quantity"],
        "unit": unit,
        "by_node": {k: round(v, 3) for k, v in sorted(values.items())},
        **stats,
    }
    if p["quantity"] == "price":
        numbers["bus_carrier"] = p["bus_carrier"]
    if ref_reading is not None:
        numbers["reference_by_node"] = {
            k: round(v, 3) for k, v in sorted(ref_reading[1].items())
        }

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
