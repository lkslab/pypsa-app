"""The two-pass layout of a conversion graph that spans several sectors.

One Kamada-Kawai pass inside each sector, over its own nodes and the edges among
them, then one over the sectors, which sit closer the more edges run between
them and are packed until no two ellipses touch. Pure functions over plain keys
and edges, in nominal pixel units the client fits to its canvas.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import networkx as nx

from pypsa_app.backend.schemas.charts import GraphSector
from pypsa_app.backend.services.charts.sectors import OTHER, SECTORS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

Key = tuple[str, str]
Point = tuple[float, float]

# Nearest neighbours inside a sector sit this far apart, an ellipse leaves
# `_PAD` around its nodes for their labels, and two ellipses keep `_GAP`.
_PITCH = 58.0
_PAD = 30.0
_MIN_RX = 48.0
_MIN_RY = 34.0
_GAP = 36.0
# No two nodes of a sector closer than this, so the leaves around a busy hub
# stay apart enough to hover one at a time.
_MIN_SEP = _PITCH
_SPREAD_ROUNDS = 200
_PACK_ROUNDS = 400
# A packed arrangement wider than this (width over height) is squeezed
# sideways and packed again, each squeeze keeping this much of x.
_TARGET_ASPECT = 1.15
_SQUEEZE = 0.9
_SQUEEZES = 12
# The gap two packed sectors keep grows by this many `_GAP`s when no edge runs
# between them, less the more edges do.
_APART = 1.5
# How much nearer two sectors sit for the edges between them.
_PULL = 0.6
_COINCIDENT = 1e-9
# Stress majorization rounds that settle Kamada-Kawai's sector centres, and the
# largest move that counts as settled.
_SETTLE_ROUNDS = 5000
_SETTLED = 1e-10
_THIN = 1e-9
_DECIMALS = 4


def _round(value: float) -> float:
    """Round to `_DECIMALS`, with no negative zero, so platforms serialise alike."""
    return round(value, _DECIMALS) + 0.0


def sector_order(sectors: Iterable[str]) -> list[str]:
    """`SECTORS` order, then any other name sorted, `Other` last."""
    present = set(sectors)
    return [s for s in (*SECTORS, OTHER) if s in present]


def _pitched[K: Key](positions: dict[K, Point]) -> dict[K, Point]:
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


def _spread[K: Key](positions: dict[K, Point]) -> dict[K, Point]:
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


def _at_origin[K: Key](
    positions: dict[K, Point],
) -> tuple[dict[K, Point], float, float]:
    """`positions` shifted to start at (0, 0), and their width and height."""
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    left, top = min(xs), min(ys)
    return (
        {k: (x - left, y - top) for k, (x, y) in positions.items()},
        max(xs) - left,
        max(ys) - top,
    )


def weighted_graph[K: Key](keys: list[K], edges: list[tuple[K, K, str, float]]) -> Any:
    """Undirected graph on `keys`, each edge as long as its shortest parallel."""
    graph: Any = nx.Graph()
    graph.add_nodes_from(keys)
    for source, target, _, length in edges:
        previous = graph.get_edge_data(source, target, {}).get("length")
        graph.add_edge(source, target, length=min(length, previous or length))
    return graph


def stable_subgraph(graph: Any, nodes: Any) -> Any:
    """The subgraph on `nodes` with nodes and edges in `graph`'s order.

    `Graph.subgraph` iterates a node set in hash order, which would make the
    Kamada-Kawai start, and so the layout, differ from run to run.
    """
    keep = set(nodes)
    sub = nx.Graph()
    sub.add_nodes_from(n for n in graph.nodes if n in keep)
    sub.add_edges_from(
        (u, v, d) for u, v, d in graph.edges(data=True) if u in keep and v in keep
    )
    return sub


def _local_layout[K: Key](graph: Any, members: list[K]) -> dict[K, Point]:
    """One sector's nodes: Kamada-Kawai per connected part, the parts packed
    on shelves, nearest neighbours `_PITCH` apart."""
    sub = stable_subgraph(graph, members)
    parts = sorted(nx.connected_components(sub), key=lambda c: (-len(c), sorted(c)))
    placed: list[tuple[dict[K, Point], float, float]] = []
    for part in parts:
        if len(part) == 1:
            placed.append(({next(iter(part)): (0.0, 0.0)}, 0.0, 0.0))
            continue
        raw = nx.kamada_kawai_layout(stable_subgraph(sub, part), weight="length")
        pitched = _pitched({k: (float(p[0]), float(p[1])) for k, p in raw.items()})
        placed.append(_at_origin(_spread(pitched)))
    if len(placed) == 1:
        return placed[0][0]
    area = sum((w + _PITCH) * (h + _PITCH) for _, w, h in placed)
    shelf = max(math.sqrt(area) * 1.4, *(w for _, w, _ in placed))
    positions: dict[K, Point] = {}
    x = y = row_height = 0.0
    for part_positions, w, h in placed:
        if x > 0 and x + w > shelf:
            x, y, row_height = 0.0, y + row_height + _PITCH, 0.0
        for k, (px, py) in part_positions.items():
            positions[k] = (x + px, y + py)
        x += w + _PITCH
        row_height = max(row_height, h)
    return positions


def _radii(local: Mapping[Any, Point], w: float, h: float) -> tuple[float, float]:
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
    centres = _settled(
        order, dist, [(float(raw[s][0]), float(raw[s][1])) for s in order]
    )
    return _packed(order, radii, between, centres)


def _settled(
    order: list[str], dist: dict[str, dict[str, float]], start: list[Point]
) -> dict[str, Point]:
    """`start` run to the Kamada-Kawai minimum, then turned to a fixed pose.

    SciPy stops Kamada-Kawai short of its minimum at a point that differs
    between platforms, and the packing amplifies that into visibly different
    centres. Stress majorization in plain Python finishes the descent, and
    centring, turning the main axis along x and mirroring to a fixed sign
    remove the rotation the energy leaves free.
    """
    n = len(order)
    if n <= 1:
        return dict.fromkeys(order, (0.0, 0.0))
    target = [[dist[a][b] if a != b else 0.0 for b in order] for a in order]
    # Kamada-Kawai's unit box scaled to the target distances, weight 1/d^2.
    num = den = 0.0
    for i in range(n):
        for j in range(i + 1, n):
            e = math.dist(start[i], start[j])
            num += e / target[i][j]
            den += e * e / target[i][j] ** 2
    scale = num / den if den > 0 else 1.0
    points = [[x * scale, y * scale] for x, y in start]
    for _ in range(_SETTLE_ROUNDS):
        moved = 0.0
        for i in range(n):
            sx = sy = sw = 0.0
            for j in range(n):
                if j == i:
                    continue
                d = target[i][j]
                w = 1 / (d * d)
                dx = points[i][0] - points[j][0]
                dy = points[i][1] - points[j][1]
                e = math.hypot(dx, dy)
                ux, uy = (dx / e, dy / e) if e > _COINCIDENT else (0.0, 0.0)
                sx += w * (points[j][0] + d * ux)
                sy += w * (points[j][1] + d * uy)
                sw += w
            x, y = sx / sw, sy / sw
            moved = max(moved, abs(x - points[i][0]), abs(y - points[i][1]))
            points[i] = [x, y]
        if moved < _SETTLED:
            break
    return dict(zip(order, _posed(points), strict=True))


def _posed(points: list[list[float]]) -> list[Point]:
    """`points` centred on their mean, their main axis along x, and mirrored so
    the order-weighted sums of x and y are not negative."""
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    xs = [p[0] - mx for p in points]
    ys = [p[1] - my for p in points]
    sxx = sum(x * x for x in xs)
    syy = sum(y * y for y in ys)
    sxy = sum(x * y for x, y in zip(xs, ys, strict=True))
    angle = 0.5 * math.atan2(2 * sxy, sxx - syy)
    cos, sin = math.cos(angle), math.sin(angle)
    turned = [
        (x * cos + y * sin, -x * sin + y * cos) for x, y in zip(xs, ys, strict=True)
    ]
    fx = -1.0 if sum((i + 1) * x for i, (x, _) in enumerate(turned)) < 0 else 1.0
    fy = -1.0 if sum((i + 1) * y for i, (_, y) in enumerate(turned)) < 0 else 1.0
    return [(x * fx, y * fy) for x, y in turned]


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


def layout[K: Key](
    keys: list[K], edges: list[tuple[K, K, str, float]], sector_of_key: Mapping[K, str]
) -> tuple[dict[K, Point], list[GraphSector]]:
    """Every node's position and every sector's ellipse, rounded to four decimals.

    Ellipses come in `SECTORS` order, `Other` last.
    """
    graph = weighted_graph(keys, edges)
    between: dict[frozenset[str], int] = {}
    for source, target, _, _ in edges:
        pair = frozenset((sector_of_key[source], sector_of_key[target]))
        if len(pair) > 1:
            between[pair] = between.get(pair, 0) + 1
    groups: dict[str, list[K]] = {}
    for key in keys:
        groups.setdefault(sector_of_key[key], []).append(key)
    order = sector_order(groups)
    local: dict[str, dict[K, Point]] = {}
    radii: dict[str, tuple[float, float]] = {}
    for sector in order:
        positions, w, h = _at_origin(_local_layout(graph, groups[sector]))
        local[sector] = {k: (x - w / 2, y - h / 2) for k, (x, y) in positions.items()}
        radii[sector] = _radii(local[sector], w, h)
    centres = _centres(order, radii, between)
    placed: dict[K, Point] = {}
    for sector in order:
        cx, cy = centres[sector]
        for k, (x, y) in local[sector].items():
            placed[k] = (_round(cx + x), _round(cy + y))
    ellipses = [
        GraphSector(
            name=sector,
            cx=_round(centres[sector][0]),
            cy=_round(centres[sector][1]),
            rx=_round(radii[sector][0]),
            ry=_round(radii[sector][1]),
        )
        for sector in order
    ]
    return placed, ellipses
