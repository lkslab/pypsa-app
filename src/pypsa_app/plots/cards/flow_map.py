#!/usr/bin/env python
"""flow_map: gross energy flows between transmission nodes on a map.

Results card (the spatial sibling of energy_flows' Sankey): what actually
MOVED between regions on a SOLVED network. Each corridor carries two
arrows, one per direction, thickness proportional to the gross flow in
that direction summed over the weighted year and measured at the sending
end; an idle direction draws no arrow, an idle corridor stays as the bare
line. `carrier` switches the transport system: elec (AC lines + DC
links), or the gas / H2 / co2 pipeline networks of sector-coupled runs --
arrows recolored by carrier family. Pipeline endpoints land on their AC
node via the buses' `location` column, so every system draws on the same
skeleton.

Ported from zygon's plots/flow_map.py onto the --source/--reference CLI
contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.flow_map --network NC \
        --source '{"kind": "network"}' \
        --params '{"carrier": "H2"}' --outdir DIR
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from matplotlib import patheffects as pe

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pandas as pd
    import pypsa
    from matplotlib.axes import Axes

    Ring = list[tuple[float, float]]

PLOT_ID = "flow_map"
SCHEMA = {
    "carrier": {
        "type": str,
        "default": "elec",
        "choices": ["elec", "gas", "H2", "co2"],
        "help": "transport system: elec = AC lines + DC links; gas / H2 / "
        "co2 = the pipeline networks",
    },
    "top_flows": {
        "type": int,
        "default": 12,
        "help": "list the N largest corridors in the numbers",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}


class CarrierSpec(TypedDict):
    label: str
    lines: bool
    links: tuple[str, ...]
    rep: str
    unit: str


# per-system component selection; `rep` names the palette entry the arrows
# take (house route: house_style.color_for, never a hand-picked hex). CO2
# pipelines move tonnes, not energy -- the unit follows the system.
CARRIERS: dict[str, CarrierSpec] = {
    "elec": {
        "label": "electricity",
        "lines": True,
        "links": ("DC",),
        "rep": "electricity",
        "unit": "TWh",
    },
    "gas": {
        "label": "gas",
        "lines": False,
        "links": ("gas pipeline", "gas pipeline new"),
        "rep": "gas",
        "unit": "TWh",
    },
    "H2": {
        "label": "hydrogen",
        "lines": False,
        "links": ("H2 pipeline", "H2 pipeline retrofitted"),
        "rep": "H2",
        "unit": "TWh",
    },
    "co2": {
        "label": "CO2",
        "lines": False,
        "links": ("CO2 pipeline",),
        "rep": "co2",
        "unit": "Mt",
    },
}

_FLOW_LADDER = (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)
Flows = dict[tuple[str, str], list[float]]


def systems_present(net: pypsa.Network) -> list[str]:
    carriers = set(net.links.carrier) if "carrier" in net.links else set()
    return [
        k
        for k, s in CARRIERS.items()
        if (s["lines"] and len(net.lines)) or carriers & set(s["links"])
    ]


def readings(
    net: pypsa.Network, spec: CarrierSpec, carrier: str, *, strict: bool
) -> tuple[pd.DataFrame, Flows]:
    """(buses, {(a, b): [fwd, bwd]}) with a < b, endpoints rolled onto
    transmission nodes -- paired one-directional pipeline twins and
    parallel lines fold into one corridor."""
    nodes, to_node = lib.transmission_nodes(net)
    buses = nodes.loc[sorted(nodes.index)]

    def node_of(bus: str) -> str | None:
        if bus in to_node:
            return to_node[bus]
        if "location" in net.buses.columns and bus in net.buses.index:
            loc = net.buses.loc[bus, "location"]
            if loc in nodes.index:
                return str(loc)
        return None

    w = net.snapshot_weightings.objective
    flows: Flows = {}
    n_comp, n_solved = 0, 0

    def add(b0: str, b1: str, p0: pd.Series) -> None:
        na, nb = node_of(b0), node_of(b1)
        if na is None or nb is None or na == nb:
            return
        fwd = float((p0.clip(lower=0) * w).sum()) / 1e6
        bwd = float((-p0.clip(upper=0) * w).sum()) / 1e6
        a, b = sorted((na, nb))
        slot = flows.setdefault((a, b), [0.0, 0.0])
        if (na, nb) == (a, b):
            slot[0] += fwd
            slot[1] += bwd
        else:
            slot[0] += bwd
            slot[1] += fwd

    pairs = []
    if spec["lines"]:
        pairs.append((net.lines, net.lines_t.p0))
    if not net.links.empty and "carrier" in net.links:
        pairs.append((net.links[net.links.carrier.isin(spec["links"])], net.links_t.p0))
    for df, p0s in pairs:
        n_comp += len(df)
        for name in df.index:
            if name in p0s:
                n_solved += 1
                add(df.loc[name, "bus0"], df.loc[name, "bus1"], p0s[name])

    # elec renders even with zero corridors (isolated one-node or per-node
    # copper-plate networks are honest, if empty, maps); a pipeline system
    # that does not exist is a wrong ask -- error with what the network does
    # have, the agent's self-correction surface
    if strict and n_comp == 0 and carrier != "elec":
        have = ", ".join(systems_present(net)) or "none"
        msg = (
            f"error: no '{carrier}' transport in this network -- transport "
            f"systems present: {have}"
        )
        sys.exit(msg)
    if strict and n_comp > 0 and n_solved == 0:
        sys.exit(
            "error: flow_map needs a SOLVED network -- no dispatch time "
            f"series on the {carrier} transport components"
        )
    return buses, flows


def extent_of(
    bus_frames: list[pd.DataFrame], ring_sets: list[list[Ring] | None]
) -> tuple[float, float, float, float]:
    # frame on the regions the model actually covers when we have them; bus
    # coordinates are only the fallback (see network_map)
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


def draw(  # noqa: PLR0913, PLR0917 (ported verbatim from zygon's flow_map draw)
    ax: Axes,
    buses: pd.DataFrame,
    flows: Flows,
    wmax: float,
    extent: tuple[float, float, float, float],
    label: str,
    spec: CarrierSpec,
    color: str,
    regions: list[Ring],
) -> None:
    house_style.draw_basemap(ax, extent)
    house_style.draw_model_regions(ax, regions)
    for (a, b), (fwd, bwd) in sorted(flows.items()):
        pa = (buses.loc[a, "x"], buses.loc[a, "y"])
        pb = (buses.loc[b, "x"], buses.loc[b, "y"])
        if max(fwd, bwd) < 0.005 * wmax:
            # only an idle corridor keeps the bare line; under arrows it
            # would just clutter the two-way reading
            ax.plot(
                [pa[0], pb[0]],
                [pa[1], pb[1]],
                lw=0.7,
                alpha=0.8,
                color=house_style.THEME["soft"],
                zorder=1,
                solid_capstyle="round",
            )
        house_style.flow_arrows(ax, pa, pb, fwd, bwd, wmax, color)
    ax.scatter(
        buses.x,
        buses.y,
        s=45,
        color=house_style.BASES["elec"],
        edgecolor="white",
        linewidth=1.3,
        zorder=3,
    )
    for b in buses.index:
        ax.annotate(
            b,
            (buses.loc[b, "x"], buses.loc[b, "y"]),
            fontsize=7.5,
            ha="center",
            va="bottom",
            xytext=(0, 5),
            textcoords="offset points",
            color=house_style.THEME["ink"],
            zorder=4,
            path_effects=[
                pe.withStroke(linewidth=2.5, foreground=house_style.THEME["land"])
            ],
        )
    if flows and label != "run":
        refs = [v for v in _FLOW_LADDER if v <= wmax][-1:]
        refs += [v for v in _FLOW_LADDER if v <= refs[0] / 4][-1:] if refs else []
        house_style.map_flow_legend(ax, extent, refs, wmax, color, unit=spec["unit"])
    if not flows:
        x0, x1, y0, y1 = extent
        ax.annotate(
            f"no {spec['label']} transport in this network",
            ((x0 + x1) / 2, (y0 + y1) / 2),
            ha="center",
            va="center",
            fontsize=10,
            color=house_style.THEME["soft"],
            zorder=4,
        )
    if label:
        ax.set_title(label, fontsize=12, loc="left")


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    spec = CARRIERS[p["carrier"]]
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()

    buses, flows = readings(n, spec, p["carrier"], strict=True)
    ref_reading = (
        readings(ref, spec, p["carrier"], strict=False) if ref is not None else None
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

    wmax = max(
        [v for fb in flows.values() for v in fb]
        + ([v for fb in ref_reading[1].values() for v in fb] if ref_reading else [])
        + [1e-9]
    )

    gross = sum(f + b for f, b in flows.values())
    headline = (
        f"Gross {spec['label']} flows — {len(flows)} corridors, "
        f"{gross:,.1f} {spec['unit']} moved"
    )
    color = house_style.color_for(spec["rep"])
    title = p["title"] or (
        headline + (" (left: baseline, right: run)" if ref_reading else "")
    )
    if ref_reading is None:
        extent = extent_of([buses], [regions])
        fig, ax = plt.subplots(figsize=(7.5, 7))
        draw(ax, buses, flows, wmax, extent, "", spec, color, regions)
        ax.set_title(title, fontsize=14)
    else:
        ref_buses, ref_flows = ref_reading
        extent = extent_of([buses, ref_buses], [regions, ref_regions])
        fig, (axl, axr) = plt.subplots(1, 2, figsize=(13, 6.5))
        draw(
            axl,
            ref_buses,
            ref_flows,
            wmax,
            extent,
            "baseline",
            spec,
            color,
            ref_regions,
        )
        draw(axr, buses, flows, wmax, extent, "run", spec, color, regions)
        lib.suptitle(fig, title)

    top = sorted(flows.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    top_flows = [
        {"from": a, "to": b, "fwd": round(f, 3), "bwd": round(b_, 3)}
        for (a, b), (f, b_) in top[: p["top_flows"]]
    ]
    caption = (
        f"gross {spec['label']} flow per corridor and direction over the "
        f"weighted year ({spec['unit']}/a), measured at the sending end; two "
        "arrows per corridor, thickness proportional to flow, an idle "
        "direction draws no arrow"
        + ("; dashed outlines = the model's onshore regions" if regions else "")
        + ("; baseline left, run right, shared scales" if ref_reading else "")
        + f". {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    numbers: dict[str, Any] = {
        "carrier": p["carrier"],
        "unit": spec["unit"],
        "corridors": len(flows),
        "gross_total": round(gross, 3),
        "net_total": round(sum(abs(f - b) for f, b in flows.values()), 3),
        "top_flows": top_flows,
    }
    if ref_reading is not None:
        numbers["baseline_gross_total"] = round(
            sum(f + b for f, b in ref_reading[1].values()), 3
        )

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
