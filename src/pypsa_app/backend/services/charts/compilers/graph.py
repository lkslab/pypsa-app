"""The conversion graph: bus carriers as hubs, components drawn between them,
each sector laid out on its own and encircled by an ellipse.

The layout is two Kamada-Kawai passes: one inside each sector, over the
sector's own nodes and the edges among them, and one over the sectors, which
sit closer the more edges run between them, spread until no two ellipses
touch. The ellipses are emitted in the series' own coordinates (`sectors` on
the series) and drawn by the client, which keeps them under the nodes through
zoom and pan.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import networkx as nx

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.sectors import OTHER, SECTORS
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

MAX_NODES = 400
_SYMBOL: dict[str, tuple[str, int]] = {
    "bus": ("circle", 22),
    "link": ("diamond", 14),
    "generator": ("triangle", 12),
    "storage": ("roundRect", 12),
}
_SIDE_PORT_LENGTH = 2.0
_WIDTH = 690
_TOP = 8
_SIDE = 8
_BOTTOM = 8
_LABEL_FLIP = 0.8
# The sector layout, in nominal pixels before the fit to the card: the
# distance nearest neighbours inside a sector sit apart, the room an ellipse
# leaves around its nodes for their labels, the smallest ellipse, and the gap
# between two ellipses.
_PITCH = 58.0
_PAD = 30.0
_MIN_RX = 48.0
_MIN_RY = 34.0
_GAP = 36.0
# No two nodes of a sector closer than this, so the leaves around a busy hub
# stay apart enough to hover one at a time; and the rounds the push-apart takes.
_MIN_SEP = _PITCH
_SPREAD_ROUNDS = 200
# The rounds the sector packing takes to part overlapping ellipses.
_PACK_ROUNDS = 400
# A packed arrangement wider than this (width over height) is squeezed
# sideways and packed again, so the sectors stack into the card's height
# instead of shrinking to fit its width; each squeeze keeps this much of x.
_TARGET_ASPECT = 1.15
_SQUEEZE = 0.9
_SQUEEZES = 12
# The gap two packed sectors keep grows by this many `_GAP`s when no edge runs
# between them, less the more edges do, so connected sectors stay nearer.
_APART = 1.5
# How much nearer two sectors sit for the edges between them (none: 1.6 times
# the sum of their radii apart; many: just over 1).
_PULL = 0.6
# Two invisible nodes at the ellipses' extent, so the card fits the ellipses
# and not only the nodes.
FRAME_KIND = "frame"
# Below this distance two sector centres count as one point.
_COINCIDENT = 1e-9
# A bounding box side under this is a line, not a box.
_THIN = 1e-9
# Room the frame leaves for the sector names, which sit left of and above the
# ellipses' upper-left diagonal, in the fitted width's pixels.
_FRAME_PAD_LEFT = 64.0
_FRAME_PAD_TOP = 14.0

Key = tuple[str, str]
Edge = tuple[Key, Key, str, float]
Point = tuple[float, float]


@dataclass(frozen=True)
class Link:
    """A link carrier: the bus carriers it draws from and the ones it feeds."""

    carrier: str
    inputs: list[str]
    outputs: list[str]


@dataclass
class Topology:
    """The carrier-level structure of a network.

    `buses` are the bus carriers (the hubs); `generators`, `storage` and
    `loads` pair a carrier with the bus carrier it attaches to. The graph
    draws no loads; the flow diagram (`conversion_sankey`) ends in them.
    """

    buses: list[str]
    generators: list[tuple[str, str]] = field(default_factory=list)
    storage: list[tuple[str, str]] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    loads: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Ellipse:
    """A sector's region, axis-aligned, in the series' coordinates."""

    sector: str
    cx: float
    cy: float
    rx: float
    ry: float


def _nodes(topology: Topology) -> list[Key]:
    """Hubs first, then links, generators and storage, each kind once per carrier."""
    buses = list(dict.fromkeys(topology.buses))
    wanted = [
        *(b for _, b in topology.generators),
        *(b for _, b in topology.storage),
        *(b for link in topology.links for b in (*link.inputs, *link.outputs)),
    ]
    buses += [b for b in dict.fromkeys(wanted) if b not in buses]
    keys: list[Key] = [("bus", b) for b in buses]
    keys += [("link", link.carrier) for link in topology.links]
    keys += [("generator", c) for c, _ in topology.generators]
    keys += [("storage", c) for c, _ in topology.storage]
    return list(dict.fromkeys(keys))


def _edges(topology: Topology) -> list[Edge]:
    """`(source, target, bus carrier, layout length)` per edge, in draw order."""
    edges: list[Edge] = [
        (("generator", c), ("bus", b), b, 1.0) for c, b in topology.generators
    ]
    for c, b in topology.storage:
        edges.append((("bus", b), ("storage", c), b, 1.0))
        edges.append((("storage", c), ("bus", b), b, 1.0))
    for link in topology.links:
        node: Key = ("link", link.carrier)
        for i, bus in enumerate(dict.fromkeys(link.inputs)):
            edges.append(
                (("bus", bus), node, bus, 1.0 if i == 0 else _SIDE_PORT_LENGTH)
            )
        for i, bus in enumerate(dict.fromkeys(link.outputs)):
            edges.append(
                (node, ("bus", bus), bus, 1.0 if i == 0 else _SIDE_PORT_LENGTH)
            )
    return edges


def _names(keys: list[Key]) -> dict[Key, str]:
    """The carrier, qualified by kind where two kinds share it.

    A pypsa-eur store often carries its bus's name; the bus keeps the plain
    name and the others say what they are, so every node name is unique.
    """
    kinds_of: dict[str, set[str]] = {}
    for kind, carrier in keys:
        kinds_of.setdefault(carrier, set()).add(kind)
    return {
        (kind, carrier): carrier
        if kind == "bus" or kinds_of[carrier] == {kind}
        else f"{carrier} ({kind})"
        for kind, carrier in keys
    }


def sector_order(sectors: Iterable[str]) -> list[str]:
    """`SECTORS` order, then any other name sorted, `Other` last."""
    present = set(sectors)
    known = [s for s in SECTORS if s in present]
    rest = sorted(s for s in present if s not in SECTORS and s != OTHER)
    return [*known, *rest, *([OTHER] if OTHER in present else [])]


def _pitched(positions: dict[Key, Point]) -> dict[Key, Point]:
    """`positions` scaled so the median nearest-neighbour distance is `_PITCH`."""
    points = list(positions.values())
    nearest: list[float] = []
    for i, (x, y) in enumerate(points):
        others = [math.hypot(x - u, y - v) for j, (u, v) in enumerate(points) if j != i]
        if others:
            nearest.append(min(others))
    if not nearest:
        return positions
    nearest.sort()
    median = nearest[len(nearest) // 2]
    if median <= 0:
        return positions
    factor = _PITCH / median
    return {k: (x * factor, y * factor) for k, (x, y) in positions.items()}


def _spread(positions: dict[Key, Point]) -> dict[Key, Point]:
    """`positions` pushed apart pairwise until no two sit under `_MIN_SEP`
    (or the rounds run out). Two coincident nodes part along a fixed angle per
    pair, so the layout stays deterministic."""
    keys = sorted(positions)
    points = [list(positions[k]) for k in keys]
    for _ in range(_SPREAD_ROUNDS):
        moved = False
        for i in range(len(points)):
            for j in range(i + 1, len(points)):
                dx = points[j][0] - points[i][0]
                dy = points[j][1] - points[i][1]
                d = math.hypot(dx, dy)
                if d >= _MIN_SEP:
                    continue
                if d < _COINCIDENT:
                    angle = (i * 7 + j * 13) % 360 * math.pi / 180
                    dx, dy, d = math.cos(angle), math.sin(angle), 1.0
                push = (_MIN_SEP - d) / 2
                ux, uy = dx / d, dy / d
                points[i][0] -= ux * push
                points[i][1] -= uy * push
                points[j][0] += ux * push
                points[j][1] += uy * push
                moved = True
        if not moved:
            break
    return {k: (p[0], p[1]) for k, p in zip(keys, points, strict=True)}


def _at_origin(positions: dict[Key, Point]) -> tuple[dict[Key, Point], float, float]:
    """`positions` shifted to start at (0, 0), and their width and height."""
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    left, top = min(xs), min(ys)
    return (
        {k: (x - left, y - top) for k, (x, y) in positions.items()},
        max(xs) - left,
        max(ys) - top,
    )


def _local_layout(graph: Any, members: list[Key]) -> dict[Key, Point]:
    """One sector's nodes: Kamada-Kawai per connected part, the parts packed
    on shelves, nearest neighbours `_PITCH` apart."""
    sub = graph.subgraph(members)
    parts = sorted(nx.connected_components(sub), key=lambda c: (-len(c), sorted(c)))
    placed: list[tuple[dict[Key, Point], float, float]] = []
    for part in parts:
        if len(part) == 1:
            placed.append(({next(iter(part)): (0.0, 0.0)}, 0.0, 0.0))
            continue
        raw = nx.kamada_kawai_layout(sub.subgraph(part), weight="length")
        pitched = _pitched({k: (float(p[0]), float(p[1])) for k, p in raw.items()})
        placed.append(_at_origin(_spread(pitched)))
    if len(placed) == 1:
        return placed[0][0]
    area = sum((w + _PITCH) * (h + _PITCH) for _, w, h in placed)
    shelf = max(math.sqrt(area) * 1.4, *(w for _, w, _ in placed))
    positions: dict[Key, Point] = {}
    x = y = row_height = 0.0
    for part_positions, w, h in placed:
        if x > 0 and x + w > shelf:
            x, y, row_height = 0.0, y + row_height + _PITCH, 0.0
        for k, (px, py) in part_positions.items():
            positions[k] = (x + px, y + py)
        x += w + _PITCH
        row_height = max(row_height, h)
    return positions


def _radii(local: dict[Key, Point], w: float, h: float) -> tuple[float, float]:
    """The smallest ellipse in the bounding box's proportions, centred on it,
    that holds every node of a sector, plus the label room, never under the
    floors. A point set along a line gets a flat ellipse, a full box the
    circumscribed one."""
    half_w, half_h = max(w / 2, _THIN), max(h / 2, _THIN)
    reach = max(
        (math.hypot(x / half_w, y / half_h) for x, y in local.values()), default=0.0
    )
    return (max(_MIN_RX, half_w * reach + _PAD), max(_MIN_RY, half_h * reach + _PAD))


def _radius_along(rx: float, ry: float, dx: float, dy: float) -> float:
    """How far an axis-aligned ellipse reaches along the direction `(dx, dy)`."""
    d = math.hypot(dx, dy)
    cos, sin = dx / d, dy / d
    return rx * ry / math.hypot(ry * cos, rx * sin)


def _centres(
    order: list[str],
    radii: dict[str, tuple[float, float]],
    between: dict[frozenset[str], int],
) -> dict[str, Point]:
    """Where each sector's ellipse sits: Kamada-Kawai over the sectors with
    connected ones nearer, then spread until no two ellipses touch."""
    if len(order) == 1:
        return {order[0]: (0.0, 0.0)}
    graph: Any = nx.Graph()
    graph.add_nodes_from(order)
    dist: dict[str, dict[str, float]] = {s: {} for s in order}
    for i, a in enumerate(order):
        for b in order[i + 1 :]:
            reach = max(radii[a]) + max(radii[b])
            edges = between.get(frozenset((a, b)), 0)
            dist[a][b] = dist[b][a] = reach * (1 + _PULL / (1 + edges))
            graph.add_edge(a, b)
    raw = nx.kamada_kawai_layout(graph, dist=dist)
    centres = {s: (float(p[0]), float(p[1])) for s, p in raw.items()}
    return _packed(order, radii, between, centres)


def _need(
    radii: dict[str, tuple[float, float]],
    between: dict[frozenset[str], int],
    pair: tuple[str, str],
    direction: Point,
) -> float:
    """How far apart the centres of a pair of sectors must sit along
    `direction` for their ellipses to keep their gap: `_GAP`, widened for a
    pair with few edges between them."""
    a, b = pair
    dx, dy = direction
    edges = between.get(frozenset(pair), 0)
    gap = _GAP * (1 + _APART / (1 + edges))
    return _radius_along(*radii[a], dx, dy) + _radius_along(*radii[b], dx, dy) + gap


def _packed(
    order: list[str],
    radii: dict[str, tuple[float, float]],
    between: dict[frozenset[str], int],
    centres: dict[str, Point],
) -> dict[str, Point]:
    """`centres` scaled out of Kamada-Kawai's unit box by the median pair's
    need, then pushed apart pair by pair until no two ellipses come within
    `_GAP`. Only the pairs that overlap move, so the sectors pack close
    instead of all spreading by the tightest pair's factor."""
    factors: list[float] = []
    points = {s: [x, y] for s, (x, y) in centres.items()}
    for i, a in enumerate(order):
        for b in order[i + 1 :]:
            dx = points[b][0] - points[a][0]
            dy = points[b][1] - points[a][1]
            d = math.hypot(dx, dy)
            if d < _COINCIDENT:
                points[b][0] += 1.0
                dx, d = 1.0, 1.0
            factors.append(_need(radii, between, (a, b), (dx, dy)) / d)
    factors.sort()
    scale = factors[len(factors) // 2]
    for p in points.values():
        p[0] *= scale
        p[1] *= scale
    _part(order, radii, between, points)
    for _ in range(_SQUEEZES):
        if _aspect(order, radii, points) <= _TARGET_ASPECT:
            break
        for p in points.values():
            p[0] *= _SQUEEZE
        _part(order, radii, between, points)
    return {s: (p[0], p[1]) for s, p in points.items()}


def _aspect(
    order: list[str],
    radii: dict[str, tuple[float, float]],
    points: dict[str, list[float]],
) -> float:
    """Width over height of the ellipses at `points`."""
    width = max(points[s][0] + radii[s][0] for s in order) - min(
        points[s][0] - radii[s][0] for s in order
    )
    height = max(points[s][1] + radii[s][1] for s in order) - min(
        points[s][1] - radii[s][1] for s in order
    )
    return width / (height or 1.0)


def _part(
    order: list[str],
    radii: dict[str, tuple[float, float]],
    between: dict[frozenset[str], int],
    points: dict[str, list[float]],
) -> None:
    """Push overlapping ellipse pairs apart in place, half the deficit each."""
    for _ in range(_PACK_ROUNDS):
        moved = False
        for i, a in enumerate(order):
            for b in order[i + 1 :]:
                dx = points[b][0] - points[a][0]
                dy = points[b][1] - points[a][1]
                d = math.hypot(dx, dy)
                if d < _COINCIDENT:
                    dx, dy, d = 1.0, 0.0, 1.0
                deficit = _need(radii, between, (a, b), (dx, dy)) - d
                if deficit <= 0:
                    continue
                ux, uy = dx / d, dy / d
                points[a][0] -= ux * deficit / 2
                points[a][1] -= uy * deficit / 2
                points[b][0] += ux * deficit / 2
                points[b][1] += uy * deficit / 2
                moved = True
        if not moved:
            break


def _layout(
    keys: list[Key], edges: list[Edge], sectors: Mapping[Key, str]
) -> tuple[dict[Key, Point], list[Ellipse], int]:
    """Every node's position and every sector's ellipse, scaled alike in both
    directions to `_WIDTH` across, and the card height that keeps the layout's
    own proportions (the client fits the view without distorting it)."""
    graph: Any = nx.Graph()
    graph.add_nodes_from(keys)
    between: dict[frozenset[str], int] = {}
    for source, target, _, length in edges:
        previous = graph.get_edge_data(source, target, {}).get("length")
        graph.add_edge(source, target, length=min(length, previous or length))
        pair = frozenset((sectors[source], sectors[target]))
        if len(pair) > 1:
            between[pair] = between.get(pair, 0) + 1
    groups: dict[str, list[Key]] = {}
    for key in keys:
        groups.setdefault(sectors[key], []).append(key)
    order = sector_order(groups)
    local: dict[str, dict[Key, Point]] = {}
    radii: dict[str, tuple[float, float]] = {}
    for sector in order:
        positions, w, h = _at_origin(_local_layout(graph, groups[sector]))
        local[sector] = {k: (x - w / 2, y - h / 2) for k, (x, y) in positions.items()}
        radii[sector] = _radii(local[sector], w, h)
    centres = _centres(order, radii, between)
    placed: dict[Key, Point] = {}
    for sector in order:
        cx, cy = centres[sector]
        for k, (x, y) in local[sector].items():
            placed[k] = (cx + x, cy + y)
    left = min(centres[s][0] - radii[s][0] for s in order)
    right = max(centres[s][0] + radii[s][0] for s in order)
    top = min(centres[s][1] - radii[s][1] for s in order)
    bottom = max(centres[s][1] + radii[s][1] for s in order)
    scale_x = scale_y = _WIDTH / ((right - left) or 1.0)
    positions = {
        k: (round((x - left) * scale_x, 1), round((y - top) * scale_y, 1))
        for k, (x, y) in placed.items()
    }
    ellipses = [
        Ellipse(
            sector,
            round((centres[sector][0] - left) * scale_x, 1),
            round((centres[sector][1] - top) * scale_y, 1),
            round(radii[sector][0] * scale_x, 1),
            round(radii[sector][1] * scale_y, 1),
        )
        for sector in order
    ]
    # the frame's room for the sector names widens and heightens what is fitted
    framed_w = _WIDTH + _FRAME_PAD_LEFT
    framed_h = (bottom - top) * scale_y + _FRAME_PAD_TOP
    drawn_w = _WIDTH - 2 * _SIDE
    height = clamp_height(framed_h * drawn_w / framed_w + _TOP + _BOTTOM)
    return positions, ellipses, height


def _capped(keys: list[Key], edges: list[Edge]) -> tuple[list[Key], list[Edge]]:
    """The first `MAX_NODES` nodes (hubs first) and the edges between them."""
    if len(keys) <= MAX_NODES:
        return keys, edges
    kept = keys[:MAX_NODES]
    present = set(kept)
    return kept, [e for e in edges if e[0] in present and e[1] in present]


def _frame(ellipses: list[Ellipse]) -> list[dict[str, Any]]:
    """Two invisible nodes at the ellipses' extent, so the view fits them."""
    # the sector names sit outside the ellipses' upper left: room for them
    left = min(e.cx - e.rx for e in ellipses) - _FRAME_PAD_LEFT
    right = max(e.cx + e.rx for e in ellipses)
    top = min(e.cy - e.ry for e in ellipses) - _FRAME_PAD_TOP
    bottom = max(e.cy + e.ry for e in ellipses)
    return [
        {
            "name": f"\u200b{i}",
            "kind": FRAME_KIND,
            "sector": OTHER,
            "colorKey": color_key("sector", OTHER),
            "x": round(x, 1),
            "y": round(y, 1),
            "symbolSize": 0,
            "silent": True,
            "label": {"show": False},
            "tooltip": {"show": False},
        }
        for i, (x, y) in enumerate(((left, top), (right, bottom)))
    ]


def conversion_graph(
    topology: Topology, sectors: Mapping[Key, str] | None = None
) -> tuple[Drawn, list[str]]:
    """The graph of `topology`, and the notes for what it left out.

    Bus carriers are the hubs; a link, generator or storage carrier sits
    between them. `sectors` names every node's sector (`(kind, carrier)` →
    sector); a node it does not name, and every node without it, is `Other`.
    A graph past `MAX_NODES` keeps every hub it can, then links, generators and
    storage in that order, and says how many nodes it dropped. Every node and
    edge carries `colorKey` on the sector dimension, an edge the sector of the
    bus it touches; the series carries the sectors' ellipses.
    """
    keys = _nodes(topology)
    edges = _edges(topology)
    if not edges:
        msg = "nothing to draw: no generator, storage or link names a bus carrier"
        raise ChartRenderError(msg)
    total = len(keys)
    keys, edges = _capped(keys, edges)
    notes = (
        [
            (
                f"{total - len(keys)} of {total} nodes left out: "
                f"the graph shows at most {MAX_NODES}"
            )
        ]
        if total > len(keys)
        else []
    )
    sector_of_key = {key: (sectors or {}).get(key) or OTHER for key in keys}
    positions, ellipses, height = _layout(keys, edges, sector_of_key)
    names = _names(keys)
    items: list[dict[str, Any]] = []
    for key in keys:
        kind, _carrier = key
        symbol, size = _SYMBOL[kind]
        x, y = positions[key]
        item: dict[str, Any] = {
            "name": names[key],
            "kind": kind,
            "sector": sector_of_key[key],
            "colorKey": color_key("sector", sector_of_key[key]),
            "x": x,
            "y": y,
            "symbol": symbol,
            "symbolSize": size,
        }
        label: dict[str, Any] = {}
        if kind == "bus":
            label = {"fontSize": 12, "fontWeight": "bold"}
        if x > _LABEL_FLIP * _WIDTH:
            label["position"] = "left"
        if label:
            item["label"] = label
        items.append(item)
    items += _frame(ellipses)
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}"},
        "series": [
            {
                "type": "graph",
                "name": "conversions",
                "layout": "none",
                "roam": True,
                # fit the view alike both ways: a card narrower than `_WIDTH`
                # shrinks the graph instead of squeezing it sideways
                "preserveAspect": True,
                "scaleLimit": {"min": 0.6, "max": 4},
                "top": _TOP,
                "left": _SIDE,
                "right": _SIDE,
                "bottom": _BOTTOM,
                "data": items,
                "links": [
                    {
                        "source": names[source],
                        "target": names[target],
                        "colorKey": color_key("sector", sector_of_key[("bus", bus)]),
                    }
                    for source, target, bus, _ in edges
                ],
                "sectors": [
                    {
                        "name": e.sector,
                        "cx": e.cx,
                        "cy": e.cy,
                        "rx": e.rx,
                        "ry": e.ry,
                        "colorKey": color_key("sector", e.sector),
                    }
                    for e in ellipses
                ],
                "label": {"show": True, "position": "right", "fontSize": 10},
                "labelLayout": {"hideOverlap": True},
                "lineStyle": {"curveness": 0.25, "opacity": 0.75, "width": 1.5},
                "edgeSymbol": ["none", "arrow"],
                "edgeSymbolSize": 6,
                "emphasis": {"focus": "adjacency", "lineStyle": {"width": 3}},
            }
        ],
    }
    return Drawn(option, height), notes
