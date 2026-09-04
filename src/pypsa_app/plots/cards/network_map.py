#!/usr/bin/env python
"""network_map: transmission nodes, corridors and the attached fleet on a map.

Validation card (enderpearl blocks 01+04): the spatial skeleton the study
runs on -- where the transmission-level nodes are, what fleet sits at each
(rectangles packed flush around the node, area proportional to carrier GW --
generators + storage + power-delivering links, with co-located distribution
buses rolled up to their node), and which corridors connect them at what
capacity. By default each carrier rectangle carries a low-alpha grey inner
rectangle in its corner, area proportional to the already-built (p_nom)
share -- the colored remainder is the model's expansion. optimised=false
reads p_nom instead of p_nom_opt -- the as-built brownfield fleet. The
ground is style.draw_basemap (cached Natural Earth coastline + admin
boundaries, country borders thicker than regional); with no basemap
directory or no matching onshore regions, the map degrades to bus points on
a bus-extent frame.

Ported from zygon's plots/network_map.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.network_map --network NC \
        --source '{"kind": "network"}' \
        --params '{"layer": "fleet", "optimised": false}' --outdir DIR
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

from matplotlib import patheffects

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pandas as pd
    import pypsa
    from matplotlib.axes import Axes

    Ring = list[tuple[float, float]]
    Corridor = tuple[str, str, float, str]
    FleetByNode = dict[str, dict[str, float]]
    Readings = tuple[
        pd.DataFrame, FleetByNode, dict[str, float], list[Corridor], FleetByNode | None
    ]

PLOT_ID = "network_map"
SCHEMA = {
    "layer": {
        "type": str,
        "default": "both",
        "choices": ["fleet", "grid", "both"],
        "help": "fleet = the attached fleet per node; grid = the corridors "
        "alone; both = the full skeleton",
    },
    "optimised": {
        "type": bool,
        "default": True,
        "help": "size blocks by p_nom_opt (solved) vs p_nom (as-built "
        "brownfield fleet)",
    },
    "expansion_inset": {
        "type": bool,
        "default": True,
        "help": "grey inner rectangle per carrier, area proportional to the "
        "already-built (p_nom) share of the optimal capacity; only drawn "
        "when optimised=true -- like layer, it never moves the numbers",
    },
    "top_corridors": {
        "type": int,
        "default": 12,
        "help": "list the N largest corridors in the numbers",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

_SIZE_LADDER = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)
# fleet GW below this rounds to nothing in a figure or numbers block
_NEGLIGIBLE = 1e-3


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's network_map main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    def readings(net: pypsa.Network) -> Readings:
        nodes, _to_node = lib.transmission_nodes(net)
        buses = nodes.loc[sorted(nodes.index)]
        fleet = lib.fleet_gw_by_node(net, optimised=p["optimised"])
        # the as-built reading for the expansion insets; identical to fleet
        # on an unsolved network (fleet_gw_by_node falls back to p_nom),
        # which downstream reads as "no insets"
        brown = lib.fleet_gw_by_node(net, optimised=False) if p["optimised"] else None
        totals = {b: sum(fleet.get(b, {}).values()) for b in buses.index}
        corr: list[Corridor] = []
        for _name, ln in net.lines.iterrows():
            if ln.s_nom > 0:
                corr.append((ln.bus0, ln.bus1, float(ln.s_nom) / 1e3, "AC"))
        dc = (
            net.links[net.links.carrier == "DC"]
            if "carrier" in net.links
            else net.links.iloc[0:0]
        )
        for _name, lk in dc.iterrows():
            corr.append((lk.bus0, lk.bus1, float(lk.p_nom) / 1e3, "DC"))
        corr.sort(key=lambda c: -c[2])
        return buses, fleet, totals, corr, brown

    def extent_of(
        bus_frames: list[pd.DataFrame], ring_sets: list[list[Ring]]
    ) -> tuple[float, float, float, float]:
        # frame on the regions the model actually covers when we have them
        # (a bus-hull frame cuts off e.g. most of GB around 5 buses); bus
        # coordinates are only the fallback
        rings = [r for rs in ring_sets if rs for r in rs]
        if rings:
            xs = [x for ring in rings for x, _ in ring]
            ys = [y for ring in rings for _, y in ring]
            mx = max(0.5, 0.04 * (max(xs) - min(xs)))
            my = max(0.4, 0.04 * (max(ys) - min(ys)))
        else:
            xs = [x for bf in bus_frames for x in bf.x]
            ys = [y for bf in bus_frames for y in bf.y]
            mx = max(1.2, 0.12 * (max(xs) - min(xs)))
            my = max(1.0, 0.12 * (max(ys) - min(ys)))
        return (min(xs) - mx, max(xs) + mx, min(ys) - my, max(ys) + my)

    def draw(  # noqa: PLR0913, PLR0917 (ported verbatim from zygon's network_map draw)
        ax: Axes,
        buses: pd.DataFrame,
        fleet: FleetByNode,
        totals: dict[str, float],
        corr: list[Corridor],
        wmax: float,
        smax: float,
        extent: tuple[float, float, float, float],
        label: str,
        regions: list[Ring],
        brown: FleetByNode | None = None,
    ) -> None:
        house_style.draw_basemap(ax, extent)
        house_style.draw_model_regions(ax, regions)
        x0, x1, y0, y1 = extent
        aspect = 1 / math.cos(math.radians((y0 + y1) / 2))
        # block footprint: generous at interview node counts, shrinking
        # ~1/sqrt(n) once a map carries many nodes so blocks stay clear of
        # each other
        shrink = max(0.35, min(1.0, math.sqrt(8.0 / max(len(buses), 1))))
        rmax = 0.075 * shrink * (x1 - x0)
        area_per_gw = math.pi * rmax**2 / smax  # largest node's footprint
        if p["layer"] != "fleet":
            for b0, b1, gw, kind in corr:
                if b0 not in buses.index or b1 not in buses.index:
                    continue
                ax.plot(
                    [buses.loc[b0, "x"], buses.loc[b1, "x"]],
                    [buses.loc[b0, "y"], buses.loc[b1, "y"]],
                    lw=0.6 + 3.5 * gw / wmax,
                    alpha=0.85,
                    ls="-" if kind == "AC" else "--",
                    color=house_style.THEME["soft"],
                    zorder=1,
                    solid_capstyle="round",
                )
        tops: dict[str, float] = {}
        if p["layer"] == "grid":
            # the grid layer answers "where are the nodes and wires" -- the
            # fleet blocks there would just redraw the fleet layer faintly
            ax.scatter(
                buses.x,
                buses.y,
                s=70,
                color=house_style.BASES["elec"],
                edgecolor="white",
                linewidth=1.6,
                zorder=2,
            )
        else:
            for b in buses.index:
                if totals[b] > 0:
                    # descending, name-tiebroken: the packing is greedy, so
                    # the part order must be deterministic
                    items = sorted(
                        fleet.get(b, {}).items(), key=lambda cv: (-cv[1], cv[0])
                    )
                    parts = [(house_style.color_for(c), v) for c, v in items]
                    fracs: list[float] | None = None
                    if brown is not None:
                        bn = brown.get(b, {})
                        fracs = [
                            min(1.0, bn.get(c, 0.0) / v) if v > 0 else 0.0
                            for c, v in items
                        ]
                    above, _below = house_style.node_blocks(
                        ax,
                        buses.loc[b, "x"],
                        buses.loc[b, "y"],
                        parts,
                        area_per_gw * totals[b],
                        aspect=aspect,
                        insets=fracs,
                    )
                    tops[b] = above
                else:
                    ax.scatter(
                        [buses.loc[b, "x"]],
                        [buses.loc[b, "y"]],
                        s=22,
                        color=house_style.BASES["elec"],
                        edgecolor="white",
                        linewidth=1.0,
                        zorder=2,
                    )
            if label != "run":
                refs = [v for v in _SIZE_LADDER if v <= smax][-1:]
                refs += (
                    [v for v in _SIZE_LADDER if v <= refs[0] / 4][-1:] if refs else []
                )
                house_style.map_size_legend(
                    ax, extent, refs, [area_per_gw * v for v in refs], aspect=aspect
                )
        for b in buses.index:
            ax.annotate(
                b if p["layer"] == "grid" else f"{b}\n{totals[b]:,.1f} GW",
                (buses.loc[b, "x"], buses.loc[b, "y"] + tops.get(b, 0.0)),
                fontsize=7.5,
                ha="center",
                va="bottom",
                xytext=(0, 3),
                textcoords="offset points",
                color=house_style.THEME["ink"],
                zorder=4,
                path_effects=[
                    patheffects.withStroke(
                        linewidth=2.5, foreground=house_style.THEME["land"]
                    )
                ],
            )
        if label:
            ax.set_title(label, fontsize=12, loc="left")

    buses, fleet, totals, corridors, brown = readings(n)
    ref_readings = readings(ref) if ref is not None else None

    # insets only when the optimised reading is non-empty and actually
    # differs from as-built -- an unsolved network reads p_nom for both (or
    # a zeroed p_nom_opt), and all-grey blocks would say nothing
    insets_on = bool(
        p["optimised"]
        and p["expansion_inset"]
        and brown is not None
        and fleet != brown
        and sum(totals.values()) > 0
    )
    ref_insets_on = bool(
        ref_readings is not None
        and p["optimised"]
        and p["expansion_inset"]
        and ref_readings[4] is not None
        and ref_readings[1] != ref_readings[4]
        and sum(ref_readings[2].values()) > 0
    )

    regions_map = lib.onshore_regions(args.network, n)
    regions: list[Ring] = [
        ring for rings in (regions_map or {}).values() for ring in rings
    ]
    ref_regions: list[Ring] = []
    if ref is not None:
        raw_ref = getattr(args, "reference", "none") or "none"
        if raw_ref != "none":
            ref_regions_map = lib.onshore_regions(Path(raw_ref).resolve(), ref)
            ref_regions = [
                ring for rings in (ref_regions_map or {}).values() for ring in rings
            ]

    wmax = (
        max(
            [c[2] for c in corridors]
            + ([c[2] for c in ref_readings[3]] if ref_readings else [])
            + [1e-9]
        )
        or 1
    )
    smax = max(
        list(totals.values())
        + (list(ref_readings[2].values()) if ref_readings else [])
        + [1e-9]
    )

    total_gw = sum(totals.values())
    fleet_word = "Optimised" if p["optimised"] else "As-built"
    headline = {
        "fleet": f"{fleet_word} fleet — {len(buses)} nodes, {total_gw:,.1f} GW "
        "attached",
        "grid": f"Network layout — {len(buses)} nodes, {len(corridors)} corridors",
        "both": f"Network — {len(buses)} nodes, {len(corridors)} corridors, "
        f"{total_gw:,.1f} GW fleet attached",
    }[p["layer"]]
    tot_raw: dict[str, float] = {}
    for node_fleet in fleet.values():
        for c, v in node_fleet.items():
            tot_raw[c] = tot_raw.get(c, 0.0) + v
    by_carrier = {
        c: round(v, 2)
        for c, v in sorted(tot_raw.items(), key=lambda cv: -cv[1])
        if v > _NEGLIGIBLE
    }
    brown_raw: dict[str, float] = {}
    if brown is not None:
        for node_fleet in brown.values():
            for c, v in node_fleet.items():
                brown_raw[c] = brown_raw.get(c, 0.0) + v

    def carrier_legend(ax: Axes) -> None:
        if p["layer"] == "grid" or not by_carrier:
            return
        handles = [
            house_style.Patch(
                facecolor=house_style.color_for(c), label=house_style.label_for(c)
            )
            for c in list(by_carrier)[:12]
        ]
        if insets_on or ref_insets_on:
            handles.append(
                house_style.Patch(
                    facecolor=house_style.THEME["baseline"],
                    alpha=0.35,
                    edgecolor="none",
                    label="already built (p_nom)",
                )
            )
        ax.legend(
            handles=handles,
            loc="upper left",
            bbox_to_anchor=(1.01, 1.0),
            fontsize=9,
            handlelength=1.1,
        )

    title = p["title"] or (
        headline + (" (left: baseline, right: run)" if ref_readings else "")
    )
    if ref_readings is None:
        extent = extent_of([buses], [regions])
        fig, ax = plt.subplots(figsize=(7.5 if p["layer"] == "grid" else 9.2, 7))
        draw(
            ax,
            buses,
            fleet,
            totals,
            corridors,
            wmax,
            smax,
            extent,
            "",
            regions,
            brown=brown if insets_on else None,
        )
        ax.set_title(title, fontsize=14)
        carrier_legend(ax)
    else:
        ref_buses, ref_fleet, ref_totals, ref_corridors, ref_brown = ref_readings
        extent = extent_of([buses, ref_buses], [regions, ref_regions])
        fig, (axl, axr) = plt.subplots(1, 2, figsize=(13, 6.5))
        draw(
            axl,
            ref_buses,
            ref_fleet,
            ref_totals,
            ref_corridors,
            wmax,
            smax,
            extent,
            "baseline",
            ref_regions,
            brown=ref_brown if ref_insets_on else None,
        )
        draw(
            axr,
            buses,
            fleet,
            totals,
            corridors,
            wmax,
            smax,
            extent,
            "run",
            regions,
            brown=brown if insets_on else None,
        )
        carrier_legend(axr)  # before suptitle: its tight_layout reserves room
        lib.suptitle(fig, title)

    top = [
        {"from": b0, "to": b1, "gw": round(gw, 2), "kind": k}
        for b0, b1, gw, k in corridors[: p["top_corridors"]]
    ]
    cap_col = (
        "p_nom_opt (optimised)" if p["optimised"] else "p_nom (as-built brownfield)"
    )
    fleet_note = (
        "rectangles packed around each node, area proportional to carrier "
        "GW; fleet = generators + storage + power-delivering links at "
        f"{cap_col}"
    )
    if insets_on or ref_insets_on:
        fleet_note += (
            "; grey inner rectangle = already-built share (p_nom), the "
            "colored remainder is optimised expansion"
        )
    elif p["optimised"] and p["expansion_inset"] and p["layer"] != "grid":
        fleet_note += (
            " (expansion insets omitted — no distinct p_nom_opt signal in "
            "this network)"
        )
    marks = {
        "fleet": fleet_note,
        "grid": f"line width proportional to corridor capacity (max "
        f"{wmax:,.1f} GW), solid = AC, dashed = DC",
        "both": f"line width proportional to corridor capacity (max "
        f"{wmax:,.1f} GW); " + fleet_note,
    }[p["layer"]]
    caption = (
        f"{len(buses)} transmission nodes (co-located distribution buses "
        "rolled up); " + marks
        + ("; dashed outlines = the model's onshore regions" if regions else "")
        + ("; baseline left, run right, shared scales" if ref_readings else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, object] = {
        "buses": len(buses),
        "corridors": len(corridors),
        "fleet_gw_total": round(total_gw, 2),
        "fleet_gw_by_carrier": by_carrier,
        "top_corridors": top,
    }
    if p["optimised"]:
        # gated on the mode alone (not on whether insets drew), so the pin
        # key-set is deterministic; the brownfield variant gains no keys
        expanded = {
            c: max(v - brown_raw.get(c, 0.0), 0.0) for c, v in tot_raw.items()
        }
        numbers["fleet_gw_brownfield_by_carrier"] = {
            c: round(v, 2)
            for c, v in sorted(brown_raw.items(), key=lambda cv: -cv[1])
            if v > _NEGLIGIBLE
        }
        numbers["fleet_gw_expanded_by_carrier"] = {
            c: round(v, 2)
            for c, v in sorted(expanded.items(), key=lambda cv: -cv[1])
            if v > _NEGLIGIBLE
        }
        numbers["fleet_gw_brownfield_total"] = round(sum(brown_raw.values()), 2)
        numbers["fleet_gw_expanded_total"] = round(sum(expanded.values()), 2)
    if ref_readings is not None:
        numbers["baseline_fleet_gw_total"] = round(sum(ref_readings[2].values()), 2)

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
