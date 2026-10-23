"""A network on a map: a capacity pie per site, its lines and links between.

With coordinates the sites stand on the map context of their window (or the
window as land when no context could be had); without, the sites float on the
card in a layout of their own (`float_layout`), named under their pies.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import networkx as nx

from pypsa_app.backend.services.charts.compilers.polygons import (
    Pie,
    Pies,
    Points,
    Strokes,
    Window,
    polygons,
    window_ground,
)
from pypsa_app.backend.services.charts.encoding import FOLDED

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.compilers.axes import Drawn
    from pypsa_app.backend.services.charts.compilers.polygons import MapContext

# The carriers a map's legend names; the rest are summed as Other.
LEGEND_CARRIERS = 12
# The radius of the largest pie, in px: half the typical gap between sites,
# within these bounds; the smallest pie is never under `_MIN_RADIUS`.
_RADIUS = (7.0, 26.0)
_MIN_RADIUS = 3.0
# A site without capacity: a small dot in the grid's colour.
_DOT = 4.0
# A stroke's width in px: a hairline plus the square root of its share.
_STROKE = (1.1, 3.4)
# How far a link sharing its sites with a line bows out, of its length.
_BEND = 0.12
# The plot width the pies are sized for (the chat card's).
_PLOT_PX = 688.0
# Around the sites' extent: a share of it, at least this many degrees.
_PAD_SHARE = 0.1
_PAD_MIN = (1.5, 1.0)
# A window flatter or taller than this (height over width) is widened.
_ASPECT = (0.5, 1.2)
_MAX_LAT = 80.0
# A floating layout in pseudo degrees near the equator: the length of one
# edge, the room around the sites, and the smallest box (width, height).
_FLOAT_UNIT = 3.0
_FLOAT_PAD = 2.5
_FLOAT_MIN = (24.0, 10.0)
# Above this many sites a floating layout is a seeded spring layout, not KK.
_KK_LIMIT = 300


@dataclass(frozen=True)
class Site:
    """A place the map draws: its name, position and capacity per carrier."""

    name: str
    lon: float
    lat: float
    capacity: dict[str, float]


@dataclass(frozen=True)
class Branch:
    """A line or link between two sites, with its capacity."""

    kind: Literal["line", "link"]
    a: str
    b: str
    capacity: float


def map_window(
    points: list[tuple[float, float]],
    *,
    pad_share: float = _PAD_SHARE,
    pad_min: tuple[float, float] = _PAD_MIN,
) -> Window:
    """The window around `points`: padded (`pad_share` of the extent, at least
    `pad_min` degrees), and widened along its short side until its aspect sits
    within `_ASPECT`, so a long country is no sliver."""
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    pad_lon = max(pad_min[0], (east - west) * pad_share)
    pad_lat = max(pad_min[1], (north - south) * pad_share)
    west, east = west - pad_lon, east + pad_lon
    south, north = max(-_MAX_LAT, south - pad_lat), min(_MAX_LAT, north + pad_lat)
    window = Window(west, south, east, north)
    low, high = _ASPECT
    if window.aspect < low:
        grow = (low * window.width * window.aspect_scale - (north - south)) / 2
        south, north = max(-_MAX_LAT, south - grow), min(_MAX_LAT, north + grow)
    elif window.aspect > high:
        grow = ((north - south) / (high * window.aspect_scale) - window.width) / 2
        west, east = west - grow, east + grow
    return Window(west, south, east, north)


def float_layout(
    names: list[str], branches: list[Branch]
) -> dict[str, tuple[float, float]]:
    """A position per site for a network without coordinates: each connected
    piece laid out on its own (Kamada-Kawai, deterministic), the pieces packed
    in rows, largest first, centred on the origin, `_FLOAT_UNIT` to an edge."""
    graph = nx.Graph()
    graph.add_nodes_from(sorted(names))
    graph.add_edges_from((b.a, b.b) for b in branches if b.a != b.b)
    pieces: list[dict[str, tuple[float, float]]] = []
    for nodes in sorted(
        nx.connected_components(graph), key=lambda c: (-len(c), min(c))
    ):
        sub = graph.subgraph(sorted(nodes))
        if len(nodes) == 1:
            raw = {next(iter(nodes)): (0.0, 0.0)}
        elif len(nodes) > _KK_LIMIT:
            raw = nx.spring_layout(sub, seed=0)
        else:
            raw = nx.kamada_kawai_layout(sub)
        pieces.append(
            _unit_piece({k: (float(x), float(y)) for k, (x, y) in raw.items()})
        )
    placed = _pack(pieces)
    xs = [p[0] for p in placed.values()]
    ys = [p[1] for p in placed.values()]
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    return {
        k: (round((x - cx) * _FLOAT_UNIT, 4), round((y - cy) * _FLOAT_UNIT, 4))
        for k, (x, y) in placed.items()
    }


def float_window(points: list[tuple[float, float]]) -> Window:
    """The box around a floating layout: padded so edge pies and names are
    whole, and never smaller than `_FLOAT_MIN`, so two sites stay a pair on
    the card rather than its two far edges."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    half_w = max((max(xs) - min(xs)) / 2 + _FLOAT_PAD, _FLOAT_MIN[0] / 2)
    half_h = max((max(ys) - min(ys)) / 2 + _FLOAT_PAD, _FLOAT_MIN[1] / 2)
    return Window(cx - half_w, cy - half_h, cx + half_w, cy + half_h)


def _unit_piece(raw: dict[str, tuple[float, float]]) -> dict[str, tuple[float, float]]:
    """A piece scaled so its nodes sit about one unit apart, from (0, 0) up."""
    xs = [p[0] for p in raw.values()]
    ys = [p[1] for p in raw.values()]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    size = math.sqrt(len(raw))
    scale = size / span if span > 0 else 0.0
    return {
        k: ((x - min(xs)) * scale, (y - min(ys)) * scale) for k, (x, y) in raw.items()
    }


def _pack(
    pieces: list[dict[str, tuple[float, float]]],
) -> dict[str, tuple[float, float]]:
    """Pieces in rows about as wide as the whole is tall, a unit apart."""
    sizes = [
        (max(p[0] for p in piece.values()), max(p[1] for p in piece.values()))
        for piece in pieces
    ]
    area = sum((w + 1) * (h + 1) for w, h in sizes)
    row_width = max(math.sqrt(area) * 1.4, *(w for w, _ in sizes))
    out: dict[str, tuple[float, float]] = {}
    x = y = row_height = 0.0
    for piece, (w, h) in zip(pieces, sizes, strict=True):
        if x > 0 and x + w > row_width:
            x, y, row_height = 0.0, y - row_height - 1, 0.0
        for k, (px, py) in piece.items():
            out[k] = (x + px, y - py)
        x += w + 1
        row_height = max(row_height, h)
    return out


def _legend(sites: list[Site]) -> list[str]:
    """The carriers by total capacity, the largest first, folded past
    `LEGEND_CARRIERS` into Other."""
    totals: dict[str, float] = {}
    for site in sites:
        for carrier, value in site.capacity.items():
            totals[carrier] = totals.get(carrier, 0.0) + value
    ranked = sorted(totals, key=lambda c: (-totals[c], c))
    if len(ranked) <= LEGEND_CARRIERS + 1:
        return ranked
    return [*ranked[:LEGEND_CARRIERS], FOLDED]


def _slices(site: Site, legend: list[str]) -> list[tuple[str, float]]:
    """The site's slices in legend order, what the legend folds summed into
    one Other slice (with a carrier itself called Other, if any)."""
    sums: dict[str, float] = {}
    for carrier, value in site.capacity.items():
        if value > 0:
            key = carrier if carrier in legend else FOLDED
            sums[key] = sums.get(key, 0.0) + value
    order = {name: i for i, name in enumerate(legend)}
    return sorted(sums.items(), key=lambda cv: order.get(cv[0], len(order)))


def _bent(a: tuple[float, float], b: tuple[float, float]) -> list[list[float]]:
    """`a` to `b` through a point set off the straight path by `_BEND` of its
    length: a link beside a line between the same two sites stays visible."""
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]
    return [list(a), [round(mx - dy * _BEND, 4), round(my + dx * _BEND, 4)], list(b)]


def _largest_radius(points: list[tuple[float, float]], window: Window) -> float:
    """Half the median gap between a site and its nearest neighbour, in px."""
    if len(points) < 2:  # noqa: PLR2004 a lone pie takes the largest size
        return _RADIUS[1]
    scale = window.aspect_scale
    px = _PLOT_PX / max(window.width * scale, 1e-9)
    gaps = []
    for i, (x, y) in enumerate(points):
        gaps.append(
            min(
                math.hypot((x - u) * scale, y - v)
                for j, (u, v) in enumerate(points)
                if j != i
            )
        )
    gap = statistics.median(gaps) * px
    return min(_RADIUS[1], max(_RADIUS[0], gap / 2))


def network_map(
    sites: list[Site],
    branches: list[Branch],
    unit: str | None,
    *,
    window: Window,
    context: MapContext | None,
    floating: bool,
) -> tuple[Drawn, dict[str, Any]]:
    """The sites' pies and the branches between them inside `window`, and
    the maps to carry. A pie's area grows with its site's total capacity."""
    legend = _legend(sites)
    totals = {s.name: sum(v for v in s.capacity.values() if v > 0) for s in sites}
    largest = max(totals.values(), default=0.0)
    top = _largest_radius([(s.lon, s.lat) for s in sites], window)
    pies: list[Pie] = []
    bare: list[tuple[float, float, float, str]] = []
    for site in sites:
        share = totals[site.name] / largest if largest > 0 else 0.0
        radius = max(_MIN_RADIUS, top * math.sqrt(share))
        slices = _slices(site, legend)
        # a site without capacity is a dot of the grid's colour, still named
        pies.append(Pie(site.name, site.lon, site.lat, radius, slices))
        if not slices:
            bare.append((site.lon, site.lat, _DOT, site.name))
    at = {s.name: (s.lon, s.lat) for s in sites}
    strongest = max((b.capacity for b in branches), default=0.0)
    overlays: list[Any] = []
    lined = {(b.a, b.b) for b in branches if b.kind == "line"}
    for kind, role in (("line", "gridLine"), ("link", "gridLink")):
        items = [
            (
                _bent(at[b.a], at[b.b])
                if kind == "link" and (b.a, b.b) in lined
                else [list(at[b.a]), list(at[b.b])],
                round(
                    _STROKE[0]
                    + _STROKE[1]
                    * math.sqrt(b.capacity / strongest if strongest > 0 else 0),
                    2,
                ),
                f"{b.a} – {b.b}",  # noqa: RUF001 an en dash between two names
            )
            for b in branches
            if b.kind == kind and b.a in at and b.b in at
        ]
        if items:
            overlays.append(Strokes(role=role, items=items))
    if bare:
        overlays.append(Points("sites", bare, map_role="gridLine", over=True))
    overlays.append(Pies(items=pies, legend=legend, label=floating))
    ground = window_ground(window, bare=floating)
    return polygons(
        [],
        ground,
        window,
        unit=unit,
        shaded=False,
        context=context,
        overlays=tuple(overlays),
    )


__all__ = [
    "LEGEND_CARRIERS",
    "Branch",
    "Site",
    "float_layout",
    "map_window",
    "network_map",
]
