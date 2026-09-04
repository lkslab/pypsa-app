#!/usr/bin/env python
"""energy_flows: Sankey of annual energy flows (TWh/a), one network.

Results card: the whole-system picture of a SOLVED network -- primary
supply (fuel-supply generators, renewables, storage inflow, ambient heat
gained by heat pumps) through the carrier hubs (electricity, H2, gas,
heat, ...) into final demand, with conversion / transmission / storage
losses collected in one sink. Nodes are carriers; technologies are the
ribbons between them. Flows are realized dispatch -- curtailment is
forgone potential, not a flow, and is not shown. Pure round-trip storage
hubs (battery, water tanks) collapse to their cycle loss; non-energy bus
carriers (co2, tonnage buses) are excluded throughout. A technology that
consumes energy without an energy output (DAC: its products are all mass
flows) appears as its OWN demand sink, not as a loss -- the energy did its
work.

Ported from zygon's plots/energy_flows.py onto the --source/--reference
CLI contract (lib.py's module docstring). --reference is accepted:
baseline totals and signed deltas land in meta.numbers and the caption
only -- there is no Sankey-shaped comparison mark, use compare_runs for a
delta figure.

    python -m pypsa_app.plots.cards.energy_flows --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict, cast

from matplotlib import patheffects as pe
from matplotlib.patches import PathPatch, Rectangle
from matplotlib.path import Path as MplPath

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    from types import ModuleType

    import pandas as pd
    import pypsa
    from matplotlib.figure import Figure

PLOT_ID = "energy_flows"
SCHEMA = {
    "min_twh": {
        "type": float,
        "default": 0.0,
        "help": "fold flows below this TWh/a into 'other' and drop "
        "sub-threshold hubs; 0 = auto (0.3% of primary supply)",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

# bus carriers that count mass, not energy -- never Sankey nodes (unit check
# below catches the t_co2 buses; the name list covers models whose bus
# `unit` column is empty)
NON_ENERGY = {"co2", "co2 stored", "co2 sequestered", "process emissions", "none"}
ELEC = "electricity"
_EPS = 1e-6  # flow-graph noise floor
_TINY = 1e-9  # residual-edge noise floor

Node = tuple[str, str]

LOSSES: Node = ("sink", "losses")
AMBIENT: Node = ("src", "ambient heat")


class Edge(NamedTuple):
    src: Node
    dst: Node
    label: str
    v: float


class Geo(TypedDict):
    nodes: list[Node]
    cols: dict[Node, int]
    orders: dict[int, list[Node]]
    centers: dict[Node, float]
    height: dict[Node, float]
    scale: float
    size: dict[Node, float]
    ncols: int


def _disp(node: Node) -> str:
    """Raw node name -- DATA key (summarize/meta numbers), never remapped."""
    return node[1]


def _label(node: Node) -> str:
    """Front-end display name -- figure text only."""
    return house_style.label_for(node[1])


def _balance(n: pypsa.Network) -> pd.Series:
    """Snapshot-weighted energy balance, TWh, indexed
    (component, carrier, bus_carrier)."""
    s = n.statistics.energy_balance(nice_names=False)
    return (s / 1e6).sort_index()


def energy_bus_carriers(n: pypsa.Network) -> set[str]:
    units = n.buses.groupby("carrier")["unit"].first() if "unit" in n.buses else {}
    keep = set()
    for bc in set(n.buses.carrier):
        if bc in NON_ENERGY or str(units.get(bc, "")).startswith("t"):
            continue
        keep.add(bc)
    return keep


def _hub(bc: str) -> str:
    return ELEC if bc in lib.ELEC_BUS_CARRIERS else str(bc)


def _sink_name(carrier: str, hub: str, hubs: set[str]) -> str:
    c = str(carrier).strip()
    special = hubs | set(lib.ELEC_BUS_CARRIERS) | {"nan", hub, ELEC}
    if not c or c in special:
        return f"{c if c and c != 'nan' else hub} demand"
    return c


def build_flows(  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's energy_flows build_flows)
    n: pypsa.Network, min_twh: float
) -> tuple[list[Edge], dict[str, Any]]:
    """(edges, info): the folded flow graph of the solved network.

    Every edge conserves energy at the hubs it touches: link outputs are
    split pro-rata across the link's inputs, the input/output gap goes to
    the losses sink (or, when outputs exceed inputs -- heat pumps -- is
    made up by the synthetic ambient-heat source)."""
    df = _balance(n).rename("twh").reset_index()
    df.columns = ["component", "carrier", "bus_carrier", "twh"]
    df = df[df.bus_carrier.isin(energy_bus_carriers(n))]
    hubs = {_hub(bc) for bc in df.bus_carrier.unique()}

    acc: dict[tuple[Node, Node, str], float] = {}

    def add(src: Node, dst: Node, label: object, v: float) -> None:
        if v > _EPS:
            key = (src, dst, str(label))
            acc[key] = acc.get(key, 0.0) + float(v)

    def rows(comp: str) -> zip[tuple[Any, Any, Any]]:
        sub = df[df.component == comp]
        return zip(sub.carrier, sub.bus_carrier, sub.twh, strict=True)

    for carrier, bc, v in rows("Generator"):
        h, name = _hub(bc), str(carrier) or "generator"
        if v > 0:
            # fuel-supply generators carry their bus's carrier name (gas on
            # gas buses) -- suffix the source so the two nodes read apart
            src_name = f"{name} supply" if name == h else name
            add(("src", src_name), ("hub", h), name, v)
        else:  # vented heat and friends
            add(("hub", h), LOSSES, name, -v)

    for carrier, bc, v in rows("Load"):
        h = _hub(bc)
        if v < 0:
            sink = ("sink", _sink_name(carrier, h, hubs))
            add(("hub", h), sink, str(carrier) or h, -v)
        else:  # a source modeled as a load
            add(("src", str(carrier) or "load"), ("hub", h), str(carrier) or "load", v)

    for _carrier, bc, v in rows("Line"):
        if v < 0:
            add(("hub", _hub(bc)), LOSSES, "transmission", -v)

    for comp in ("StorageUnit", "Store"):
        for carrier, bc, v in rows(comp):
            h, name = _hub(bc), str(carrier) or comp
            if v > 0:  # net inflow / stock draw-down = supply
                add(("src", name), ("hub", h), name, v)
            else:
                add(("hub", h), LOSSES, f"{name} storage", -v)

    for carrier, grp in df[df.component == "Link"].groupby("carrier", sort=True):
        per: dict[str, float] = {}
        gross_out = 0.0
        for bc, v in zip(grp.bus_carrier, grp.twh, strict=True):
            per[_hub(bc)] = per.get(_hub(bc), 0.0) + float(v)
            if v > 0:
                gross_out += float(v)
        ins = {h: -v for h, v in sorted(per.items()) if v < -_EPS}
        outs = {h: v for h, v in sorted(per.items()) if v > _EPS}
        name = str(carrier) or "link"
        if not ins and not outs:
            continue
        if not outs:
            # net consumer at every hub. Two very different cases: transport
            # whose ends merged into one hub (distribution grid, DC,
            # pipelines -- it DID supply an energy bus, the net is a loss)
            # vs a true end use whose outputs are all non-energy (DAC -- the
            # energy did its work, an own demand sink, not a loss)
            dst = LOSSES if gross_out > _EPS else ("sink", name)
            for h, v in ins.items():
                add(("hub", h), dst, name, v)
            continue
        if not ins:  # fed only by excluded carriers
            for h, v in outs.items():
                add(("src", name), ("hub", h), name, v)
            continue
        total_in, total_out = sum(ins.values()), sum(outs.values())
        if total_out > total_in + _EPS:  # heat-pump gain
            ins["__ambient__"] = total_out - total_in
            total_in = total_out
        loss = max(total_in - total_out, 0.0)
        for j, vin in sorted(ins.items()):
            share = vin / total_in
            src_node: Node = AMBIENT if j == "__ambient__" else ("hub", j)
            for k, vout in sorted(outs.items()):
                add(src_node, ("hub", k), name, share * vout)
            if loss:
                add(src_node, LOSSES, name, share * loss)

    warnings = _conservation_warnings(acc)
    acc = _prune_storage_hubs(acc)
    total_src = sum(v for (s, _, _), v in acc.items() if s[0] == "src")
    thr = min_twh if min_twh > 0 else max(0.003 * total_src, _EPS)
    edges, dropped = _fold(acc, thr)
    return edges, {"thr": thr, "dropped_twh": dropped, "warnings": warnings}


def _conservation_warnings(acc: dict[tuple[Node, Node, str], float]) -> list[str]:
    io: dict[str, list[float]] = {}
    for (src, dst, _label), v in acc.items():
        if src[0] == "hub":
            io.setdefault(src[1], [0.0, 0.0])[1] += v
        if dst[0] == "hub":
            io.setdefault(dst[1], [0.0, 0.0])[0] += v
    return [
        f"hub '{h}': in {i:,.2f} != out {o:,.2f} TWh/a"
        for h, (i, o) in sorted(io.items())
        if abs(i - o) > max(0.01 * max(i, o), 0.05)
    ]


def _prune_storage_hubs(
    acc: dict[tuple[Node, Node, str], float],
) -> dict[tuple[Node, Node, str], float]:
    """Collapse pure round-trip hubs (battery, water tanks: one partner hub,
    no supply, no demand) into a single cycle-loss edge -- the round trip is
    storage detail, not an energy flow the reader should trace."""
    while True:
        hubs = sorted({n[1] for k in acc for n in (k[0], k[1]) if n[0] == "hub"})
        pruned = False
        for h in hubs:
            partners: set[str] = set()
            pure = True
            for src, dst, _label in acc:
                if src == ("hub", h):
                    if dst == LOSSES:
                        continue
                    if dst[0] != "hub":
                        pure = False
                        break
                    partners.add(dst[1])
                elif dst == ("hub", h):
                    if src[0] != "hub":
                        pure = False
                        break
                    partners.add(src[1])
            if not pure or len(partners) != 1:
                continue
            p = partners.pop()
            charge = sum(
                v
                for (s, d, _lbl), v in acc.items()
                if s == ("hub", p) and d == ("hub", h)
            )
            discharge = sum(
                v
                for (s, d, _lbl), v in acc.items()
                if s == ("hub", h) and d == ("hub", p)
            )
            if charge - discharge < -_EPS:  # net source: leave visible
                continue
            acc = {k: v for k, v in acc.items() if ("hub", h) not in (k[0], k[1])}
            if charge - discharge > _TINY:
                key = (("hub", p), LOSSES, f"{h} storage")
                acc[key] = acc.get(key, 0.0) + charge - discharge
            pruned = True
            break
        if not pruned:
            return acc


def _fold(  # noqa: PLR0912 (ported verbatim from zygon's energy_flows _fold)
    acc: dict[tuple[Node, Node, str], float], thr: float
) -> tuple[list[Edge], float]:
    """Legibility pass: drop sub-threshold hubs, fold small sources/sinks
    into 'other supply'/'other demand', merge small parallel ribbons into
    'other', drop tiny residual edges. Returns (edges, dropped_twh)."""
    dropped = 0.0
    while True:
        io: dict[str, list[float]] = {}
        for (s, d, _label), v in acc.items():
            if s[0] == "hub":
                io.setdefault(s[1], [0.0, 0.0])[1] += v
            if d[0] == "hub":
                io.setdefault(d[1], [0.0, 0.0])[0] += v
        small = sorted(h for h, (i, o) in io.items() if max(i, o) < thr)
        if not small:
            break
        dropped += max(io[small[0]])
        acc = {k: v for k, v in acc.items() if ("hub", small[0]) not in (k[0], k[1])}

    stot: dict[str, float] = {}
    ktot: dict[str, float] = {}
    for (s, d, _label), v in acc.items():
        if s[0] == "src":
            stot[s[1]] = stot.get(s[1], 0.0) + v
        if d[0] == "sink" and d != LOSSES:
            ktot[d[1]] = ktot.get(d[1], 0.0) + v
    small_src = {c for c, v in stot.items() if v < thr}
    small_sink = {c for c, v in ktot.items() if v < thr}

    by_pair: dict[tuple[Node, Node], dict[str, float]] = {}
    for (s, d, label), v in acc.items():
        sk = ("src", "other supply") if s[0] == "src" and s[1] in small_src else s
        dk = ("sink", "other demand") if d[0] == "sink" and d[1] in small_sink else d
        by_pair.setdefault((sk, dk), {})
        by_pair[(sk, dk)][label] = by_pair[(sk, dk)].get(label, 0.0) + v

    edges = []
    for (s, d), labels in sorted(by_pair.items()):
        other = 0.0
        for label, v in sorted(labels.items()):
            if v < thr and len(labels) > 1:
                other += v
            else:
                edges.append(Edge(s, d, label, v))
        if other > _TINY:
            edges.append(Edge(s, d, "other", other))

    kept = []
    for e in sorted(edges, key=lambda e: (e.src, e.dst, e.label)):
        if e.v < 0.35 * thr:
            dropped += e.v
        else:
            kept.append(e)
    return kept, dropped


# ── layout (shared by the mpl PNG and the plotly HTML) ──────────────────────


def assign_columns(edges: list[Edge]) -> dict[Node, int]:  # noqa: PLR0912 (ported verbatim from zygon's energy_flows assign_columns)
    """{node: column}: sources 0, hubs longest-path layered (cycles broken
    deterministically), all sinks in the last column."""
    hubs = sorted({n[1] for e in edges for n in (e.src, e.dst) if n[0] == "hub"})
    weight: dict[tuple[str, str], float] = {}
    put = dict.fromkeys(hubs, 0.0)
    for e in edges:
        if e.src[0] == "hub" and e.dst[0] == "hub" and e.src[1] != e.dst[1]:
            k = (e.src[1], e.dst[1])
            weight[k] = weight.get(k, 0.0) + e.v
        for node in (e.src, e.dst):
            if node[0] == "hub":
                put[node[1]] += e.v
    kept: dict[tuple[str, str], float] = {}
    for (a, b), v in weight.items():  # 2-cycles: keep the heavier way
        rv = weight.get((b, a))
        if rv is not None and (rv > v or (rv == v and (b, a) < (a, b))):
            continue
        kept[a, b] = v
    succ = {
        h: sorted((b for a, b in kept if a == h), key=lambda b: (-kept[h, b], b))
        for h in hubs
    }
    color = dict.fromkeys(hubs, 0)
    back: set[tuple[str, str]] = set()

    def dfs(u: str) -> None:
        color[u] = 1
        for w in succ[u]:
            if color[w] == 0:
                dfs(w)
            elif color[w] == 1:
                back.add((u, w))
        color[u] = 2

    for h in sorted(hubs, key=lambda h: (-put[h], h)):
        if color[h] == 0:
            dfs(h)
    acyclic = sorted(k for k in kept if k not in back)
    col = dict.fromkeys(hubs, 1)
    for _ in range(len(hubs)):
        changed = False
        for a, b in acyclic:
            if col[b] < col[a] + 1:
                col[b] = col[a] + 1
                changed = True
        if not changed:
            break
    last = max(col.values(), default=1) + 1
    cols: dict[Node, int] = {("hub", h): c for h, c in col.items()}
    for e in edges:
        for node in (e.src, e.dst):
            if node[0] == "src":
                cols[node] = 0
            elif node[0] == "sink":
                cols[node] = last
    used = sorted(set(cols.values()))
    remap = {c: i for i, c in enumerate(used)}
    return {n: remap[c] for n, c in cols.items()}


GAP = 0.018
SPAN = 0.92  # vertical span each column distributes into
MAX_GAP = 0.14  # sparse columns spread, but never fly to the edges

# semantic vertical bands, top to bottom -- the coarse ordering every network
# shares (heat over electricity over fuels; the oil chain and the synfuels
# it becomes -- kerosene, shipping methanol -- at the very bottom, just above
# losses), so the same carrier reads in the same place across figures.
# Barycenter refines WITHIN a band; keys are the palette's carrier families
# via house_style.FAM
_BAND = {
    "heat": 0,
    "hp": 0,
    "elec": 1,
    "wind": 1,
    "solar": 1,
    "hydro": 1,
    "nuclear": 1,
    "grid": 1,
    "h2": 2,
    "bio": 3,
    "gas": 4,
    "ev": 5,
    "coal": 6,
    "co2": 7,
    "other": 7,
    "oil": 8,
    "syn": 9,
}


def _family(name: str) -> str:
    fs = house_style.FAM.get(name)
    if fs is None:
        low = str(name).lower()
        fs = next(
            (f for key, f in house_style._KEYWORDS if key in low),  # noqa: SLF001 (house_style's private keyword table, the same fallback color_for uses)
            ("other", 0),
        )
    return fs[0]


def _node_bands(edges: list[Edge]) -> dict[Node, int]:
    """{node: band}: hubs from their carrier family; sources and sinks
    follow the hub they exchange the most energy with."""
    band: dict[Node, int] = {}
    partner: dict[Node, dict[Node, float]] = {}
    for e in edges:
        for n, other in ((e.src, e.dst), (e.dst, e.src)):
            if n[0] == "hub":
                band[n] = _BAND.get(_family(n[1]), 9)
            elif other[0] == "hub":
                partner.setdefault(n, {})
                partner[n][other] = partner[n].get(other, 0.0) + e.v
    for n, p in partner.items():
        best = max(sorted(p), key=lambda h: p[h])
        band[n] = band.get(best, 9)
    for e in edges:  # nodes with no hub partner at all
        for n in (e.src, e.dst):
            band.setdefault(n, 9)
    band[LOSSES] = 10
    return band


def _place(colnodes: list[Node], height: dict[Node, float]) -> dict[Node, float]:
    """Seed placement: distribute a column's nodes top-down over the
    vertical span, centered; {node: center}. Gaps widen (up to MAX_GAP)
    when a column has room."""
    total = sum(height[n] for n in colnodes)
    k = len(colnodes)
    gap = GAP if k < 2 else min(max((SPAN - total) / (k - 1), GAP), MAX_GAP)  # noqa: PLR2004 (ported single-node-column threshold from zygon's energy_flows _place)
    used = total + gap * (k - 1)
    y = min(0.5 + used / 2, 0.99)
    centers = {}
    for n in colnodes:
        centers[n] = y - height[n] / 2
        y -= height[n] + gap
    return centers


def _resolve(
    colnodes: list[Node], desired: dict[Node, float], height: dict[Node, float]
) -> dict[Node, float]:
    """Place a column's nodes (top-down order fixed) as close to their
    desired centers as the order allows: overlapping neighbours merge into
    clusters set at their members' mean desired position, then everything
    clamps into the span. This is what lets a sparse column sit WHERE its
    connections are (an oil hub low, a heat hub high) instead of centering
    on the figure; {node: center}."""
    clusters: list[list[Any]] = []  # [top, total_height, [(node, off)], want, k]
    for n in colnodes:
        h = height[n]
        clusters.append([desired[n] + h / 2, h, [(n, 0.0)], desired[n] + h / 2, 1])
        while len(clusters) > 1:
            a, b = clusters[-2], clusters[-1]
            if a[0] - a[1] - GAP >= b[0]:
                break
            off = a[1] + GAP
            merged = [
                0.0,
                off + b[1],
                a[2] + [(m, o + off) for m, o in b[2]],
                a[3] + b[3] + b[4] * off,
                a[4] + b[4],
            ]
            merged[0] = merged[3] / merged[4]
            clusters[-2:] = [merged]
    hi, lo = 0.985, 0.015
    tops = [c[0] for c in clusters]
    cur = hi  # push down from the top bound…
    for i, c in enumerate(clusters):
        tops[i] = min(tops[i], cur)
        cur = tops[i] - c[1] - GAP
    cur = lo  # …then push back up from the bottom bound
    for i in range(len(clusters) - 1, -1, -1):
        if tops[i] - clusters[i][1] < cur:
            tops[i] = cur + clusters[i][1]
        cur = tops[i] + GAP
    centers = {}
    for top, c in zip(tops, clusters, strict=True):
        for n, off in c[2]:
            centers[n] = top - off - height[n] / 2
    return centers


def layout(edges: list[Edge], cols: dict[Node, int]) -> Geo:
    """Geometry both renderers share: per-node column, vertical center and
    height (proportional to throughput), after barycenter crossing-
    reduction sweeps."""
    nodes = sorted(
        {e.src for e in edges} | {e.dst for e in edges}, key=lambda n: (cols[n], n)
    )
    put_in = dict.fromkeys(nodes, 0.0)
    put_out = dict.fromkeys(nodes, 0.0)
    for e in edges:
        put_out[e.src] += e.v
        put_in[e.dst] += e.v
    size = {n: max(put_in[n], put_out[n]) for n in nodes}
    ncols = max(cols.values()) + 1
    bycol = {c: [n for n in nodes if cols[n] == c] for c in range(ncols)}
    scale = min(
        (0.92 - GAP * (len(ns) - 1)) / max(sum(size[n] for n in ns), _TINY)
        for ns in bycol.values()
        if ns
    )
    height = {n: max(size[n] * scale, 0.006) for n in nodes}

    band = _node_bands(edges)
    orders = {
        c: sorted(ns, key=lambda n: (band[n], -size[n], n[1]))
        for c, ns in bycol.items()
    }
    centers: dict[Node, float] = {}
    for ns in orders.values():
        centers.update(_place(ns, height))
    nbr: dict[Node, list[tuple[Node, float]]] = {n: [] for n in nodes}
    for e in edges:
        nbr[e.src].append((e.dst, e.v))
        nbr[e.dst].append((e.src, e.v))
    last = ncols - 1
    for sweep in range(4):
        seq = sorted(orders) if sweep % 2 == 0 else sorted(orders, reverse=True)
        for c in seq:

            def bary(n: Node) -> float:
                ws = [(centers[o], v) for o, v in nbr[n]]
                return (
                    (sum(cv * v for cv, v in ws) / sum(v for _, v in ws))
                    if ws
                    else centers[n]
                )

            orders[c] = sorted(orders[c], key=lambda n: (band[n], -bary(n), n[1]))
            desired = {n: bary(n) for n in orders[c]}
            if c == last:  # losses at the very bottom
                desired[LOSSES] = 0.0
            centers.update(_resolve(orders[c], desired, height))
    orders[last] = [n for n in orders[last] if n != LOSSES] + (
        [LOSSES] if LOSSES in orders[last] else []
    )
    desired = {n: centers[n] for n in orders[last]}
    desired[LOSSES] = 0.0
    centers.update(_resolve(orders[last], desired, height))
    return {
        "nodes": nodes,
        "cols": cols,
        "orders": orders,
        "centers": centers,
        "height": height,
        "scale": scale,
        "size": size,
        "ncols": ncols,
    }


def _ports(edges: list[Edge], geo: Geo) -> dict[int, list[float]]:
    """Per-edge y at both ends: ribbons stack down each node edge ordered by
    partner height, so ribbons leave/arrive without crossing at the node."""
    centers, height, scale = geo["centers"], geo["height"], geo["scale"]
    top: dict[int, list[float]] = {}
    for side, anchor in (("src", 0), ("dst", 1)):
        for n in geo["nodes"]:
            mine = [i for i, e in enumerate(edges) if getattr(e, side) == n]
            other = "dst" if side == "src" else "src"
            mine.sort(
                key=lambda i: (
                    -centers[getattr(edges[i], other)],
                    getattr(edges[i], other),
                    edges[i].label,
                )
            )
            y = centers[n] + height[n] / 2
            for i in mine:
                top.setdefault(i, [0.0, 0.0])[anchor] = y
                y -= edges[i].v * scale
    return top


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if v >= 9.95 else f"{v:,.1f}"  # noqa: PLR2004 (ported display-rounding threshold from zygon's energy_flows _fmt)


def draw_mpl(plt: ModuleType, edges: list[Edge], geo: Geo, title: str) -> Figure:
    cols, centers, height = geo["cols"], geo["centers"], geo["height"]
    ncols, orders = geo["ncols"], geo["orders"]
    char_in = 0.062  # approx average 9pt character width, inches

    def label_len(n: Node) -> int:
        return len(f"{_label(n)}  {_fmt(geo['size'][n])}")

    left = max((label_len(n) for n in orders.get(0, [])), default=8)
    right = max((label_len(n) for n in orders.get(ncols - 1, [])), default=8)
    width = min(max(11.0, 2.1 * ncols + (left + right) * char_in), 20.0)
    tall = max(len(ns) for ns in orders.values())
    fig_h = min(max(5.2, 0.42 * tall + 2.4), 13.0)
    fig, ax = plt.subplots(figsize=(width, fig_h))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.set_title(title)

    nw = 0.011
    lm = left * char_in / width + 0.006
    rm = right * char_in / width + 0.006
    xs = {c: lm + (1 - lm - rm - nw) * c / max(ncols - 1, 1) for c in range(ncols)}

    ports = _ports(edges, geo)
    for i in sorted(range(len(edges)), key=lambda i: -edges[i].v):
        e = edges[i]
        y0, y1 = ports[i]
        w = e.v * geo["scale"]
        x0, x1 = xs[cols[e.src]] + nw, xs[cols[e.dst]]
        mx = (x0 + x1) / 2
        path = MplPath(
            [
                (x0, y0),
                (mx, y0),
                (mx, y1),
                (x1, y1),
                (x1, y1 - w),
                (mx, y1 - w),
                (mx, y0 - w),
                (x0, y0 - w),
                (x0, y0),
            ],
            [
                MplPath.MOVETO,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.LINETO,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CLOSEPOLY,
            ],
        )
        ax.add_patch(
            PathPatch(
                path,
                facecolor=house_style.color_for(e.label),
                edgecolor="none",
                alpha=0.5,
                zorder=1,
            )
        )

    halo = [pe.withStroke(linewidth=2.6, foreground=house_style.THEME["bg"])]
    for n in geo["nodes"]:
        c, h = cols[n], height[n]
        ax.add_patch(
            Rectangle(
                (xs[c], centers[n] - h / 2),
                nw,
                h,
                facecolor=house_style.color_for(_disp(n)),
                edgecolor="none",
                zorder=3,
            )
        )
        text = f"{_label(n)}  {_fmt(geo['size'][n])}"
        if c == 0:
            x, ha = xs[c] - 0.007, "right"
        else:
            x, ha = xs[c] + nw + 0.007, "left"
        ax.annotate(
            text,
            (x, centers[n]),
            ha=ha,
            va="center",
            fontsize=9,
            color=house_style.THEME["ink"],
            zorder=4,
            path_effects=halo,
        )
    return cast("Figure", fig)


def draw_plotly(edges: list[Edge], geo: Geo, title: str) -> Any | None:
    go = lib.try_plotly()
    if go is None:
        return None
    nodes = geo["nodes"]
    idx = {n: i for i, n in enumerate(nodes)}
    ncols = geo["ncols"]

    def rgba(hexcol: str, a: float) -> str:
        n = int(hexcol[1:], 16)
        return f"rgba({n >> 16},{(n >> 8) & 255},{n & 255},{a})"

    def clamp(v: float) -> float:
        return min(max(v, 0.001), 0.999)

    pfig = go.Figure(
        go.Sankey(
            arrangement="snap",
            node={
                "label": [_label(n) for n in nodes],
                "color": [house_style.color_for(_disp(n)) for n in nodes],
                "x": [clamp(geo["cols"][n] / max(ncols - 1, 1)) for n in nodes],
                "y": [clamp(1 - geo["centers"][n]) for n in nodes],
                "pad": 12,
                "thickness": 14,
                "line": {"width": 0},
                "hovertemplate": "%{label}: %{value:,.1f} TWh/a<extra></extra>",
            },
            link={
                "source": [idx[e.src] for e in edges],
                "target": [idx[e.dst] for e in edges],
                "value": [round(e.v, 3) for e in edges],
                "color": [rgba(house_style.color_for(e.label), 0.45) for e in edges],
                "customdata": [house_style.label_for(e.label) for e in edges],
                "hovertemplate": "%{customdata}: %{source.label} -> "
                "%{target.label}, %{value:,.1f} TWh/a<extra></extra>",
            },
        )
    )
    pfig.update_layout(
        title={"text": title, "font": {"size": 17}},
        font={
            "family": f"{house_style.THEME['font']}, DejaVu Sans, sans-serif",
            "color": house_style.THEME["ink"],
        },
        template="plotly_white",
        height=int(180 + 46 * max(len(ns) for ns in geo["orders"].values())),
    )
    return pfig


def summarize(edges: list[Edge], geo: Geo) -> dict[str, Any]:
    srcs: dict[str, float] = {}
    sinks: dict[str, float] = {}
    losses = 0.0
    flows: dict[str, float] = {}
    for e in edges:
        if e.src[0] == "src":
            srcs[_disp(e.src)] = srcs.get(_disp(e.src), 0.0) + e.v
        if e.dst == LOSSES:
            losses += e.v
        elif e.dst[0] == "sink":
            sinks[_disp(e.dst)] = sinks.get(_disp(e.dst), 0.0) + e.v
        key = f"{_disp(e.src)} > {_disp(e.dst)}"
        flows[key] = flows.get(key, 0.0) + e.v
    top = dict(sorted(flows.items(), key=lambda kv: (-kv[1], kv[0]))[:10])
    return {
        "primary_supply_twh": {k: round(v, 3) for k, v in sorted(srcs.items())},
        "final_demand_twh": {k: round(v, 3) for k, v in sorted(sinks.items())},
        "losses_twh": round(losses, 3),
        "total_supply_twh": round(sum(srcs.values()), 2),
        "total_demand_twh": round(sum(sinks.values()), 2),
        "hub_throughput_twh": {
            n[1]: round(geo["size"][n], 2)
            for n in sorted(geo["nodes"])
            if n[0] == "hub"
        },
        "top_flows_twh": {k: round(v, 2) for k, v in top.items()},
    }


def main() -> None:
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()
    # the densest card in the library: small labels over wide canvases need
    # more dots than the house 200 dpi to stay readable zoomed in
    plt.rcParams["savefig.dpi"] = 300

    edges, info = build_flows(n, p["min_twh"])
    if not edges:
        sys.exit("error: no energy flows in this network -- is it solved?")
    for w in info["warnings"]:
        print(f"warning: {w}", file=sys.stderr)  # noqa: T201 (the card contract's stderr note for a conservation mismatch)

    cols = assign_columns(edges)
    geo = layout(edges, cols)
    numbers = summarize(edges, geo)

    title = p["title"] or (
        f"Energy flows — {numbers['total_supply_twh']:,.0f} TWh/a primary supply"
    )
    fig = draw_mpl(plt, edges, geo, title)
    pfig = draw_plotly(edges, geo, title)

    caption = (
        f"Annual energy flows: {numbers['total_supply_twh']:,.0f} TWh/a supply "
        f"into {numbers['total_demand_twh']:,.0f} TWh/a final demand and "
        f"{numbers['losses_twh']:,.0f} TWh/a losses (conversion, transmission, "
        "storage cycling). Ribbon width proportional to TWh/a; flows under "
        f"{info['thr']:,.1f} TWh/a folded into 'other'"
        + (
            f" ({info['dropped_twh']:,.1f} TWh/a dropped entirely)"
            if info["dropped_twh"] > 0.5  # noqa: PLR2004 (ported drop-note threshold from zygon's energy_flows)
            else ""
        )
        + ". Realized dispatch — curtailment not shown. "
        f"{lib.resolution_note(n)}."
    )

    if ref is not None:
        ref_edges, _ref_info = build_flows(ref, p["min_twh"])
        ref_geo = layout(ref_edges, assign_columns(ref_edges))
        ref_numbers = summarize(ref_edges, ref_geo)
        deltas = {
            k: round(numbers[k] - ref_numbers[k], 2)
            for k in ("total_supply_twh", "total_demand_twh", "losses_twh")
        }
        numbers.update(
            baseline_total_supply_twh=ref_numbers["total_supply_twh"],
            baseline_total_demand_twh=ref_numbers["total_demand_twh"],
            baseline_losses_twh=ref_numbers["losses_twh"],
            delta_vs_baseline_twh=deltas,
        )
        caption += (
            f" Vs baseline: supply {deltas['total_supply_twh']:+,.1f}, demand "
            f"{deltas['total_demand_twh']:+,.1f}, losses "
            f"{deltas['losses_twh']:+,.1f} TWh/a (numbers only — use "
            "compare_runs for a delta figure)."
        )
    if note is not None:
        caption += f" {note}."

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, pfig)


if __name__ == "__main__":
    lib.run_card(main)
