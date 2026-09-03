"""Flush rectangle packing around a point.

Ported from zygon's plots/_pack_rect.py verbatim (the algorithm is
unchanged, only typed). Used by style.node_blocks: a map node's fleet
renders as rectangles packed gap-free around the node, one per carrier,
rectangle area proportional to its value.

Each piece has a fixed area A; the packer chooses its width w anywhere in
[sqrt(A/2), sqrt(2A)] (so w/h stays in [1:2, 2:1]). The extra freedom is
used to close gaps: for every boundary segment a piece could sit on, one of
the candidate widths is the segment length itself (clamped to the ratio
bounds), so pieces can exactly fill notches.

Constraints: no overlaps; every piece except the central anchor has at
least one entire side in flush contact with the rest; the union of all
pieces is a single polygon with no interior holes. Objective: minimize
sum ||center_i||^2 (greedy + refinement passes).

A rectangle is (cx, cy, hw, hh): center and half-extents. `pack` keeps the
input order (areas must be non-increasing), so caller item i maps to
placed[i]. Deterministic for a given area list.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING

from shapely import set_precision
from shapely.geometry import Polygon
from shapely.geometry import box as shp_box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

if TYPE_CHECKING:
    from collections.abc import Callable

Rect = tuple[float, float, float, float]
Segment = tuple[tuple[float, float], tuple[float, float], float, float]

TOL = 1e-6
RATIO = 2.0  # max aspect ratio (long side / short side)
_MIN_HULL_STACK = 2  # Andrew's monotone chain needs 2 points to test a turn
_MIN_POLYGON_VERTICES = 3
_AXIS_ALIGNED_RATIO = 0.5  # |ux| above this means the segment runs along x


# ---------------------------------------------------------------- geometry


def overlaps(a: Rect, b: Rect) -> bool:
    return abs(a[0] - b[0]) < a[2] + b[2] - TOL and abs(a[1] - b[1]) < a[3] + b[3] - TOL


def corners(b: Rect) -> list[tuple[float, float]]:
    x, y, hw, hh = b
    return [
        (x - hw, y - hh),
        (x + hw, y - hh),
        (x + hw, y + hh),
        (x - hw, y + hh),
    ]


def convex_hull(
    points: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    pts = sorted(set(points))
    if len(pts) <= _MIN_HULL_STACK:
        return pts

    def cross(
        o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
    ) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    upper: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= _MIN_HULL_STACK and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= _MIN_HULL_STACK and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def hull_area(points: list[tuple[float, float]]) -> float:
    hull = convex_hull(points)
    if len(hull) < _MIN_POLYGON_VERTICES:
        return 0.0
    a = 0.0
    for i in range(len(hull)):
        x1, y1 = hull[i]
        x2, y2 = hull[(i + 1) % len(hull)]
        a += x1 * y2 - x2 * y1
    return abs(a) / 2


def shp(b: Rect) -> Polygon:
    x, y, hw, hh = b
    # snap to a 1e-9 grid so flush-up-to-float-rounding faces truly coincide
    return set_precision(shp_box(x - hw, y - hh, x + hw, y + hh), 1e-9)


# ------------------------------------------------- no-gaps admissibility


def _covered(intervals: list[tuple[float, float]], lo: float, hi: float) -> bool:
    cur = lo
    for a, b in sorted(i for i in intervals if i[1] > i[0] + TOL):
        if a > cur + TOL:
            return False
        cur = max(cur, b)
        if cur >= hi - TOL:
            return True
    return cur >= hi - TOL


def fully_supported(b: Rect, others: list[Rect]) -> bool:
    """At least one entire side of b in flush contact with the others."""
    x, y, hw, hh = b
    faces: list[tuple[float, Callable[[Rect], float], str]] = [
        (x + hw, lambda o: o[0] - o[2], "v"),  # right  vs others' left
        (x - hw, lambda o: o[0] + o[2], "v"),  # left   vs others' right
        (y + hh, lambda o: o[1] - o[3], "h"),  # top    vs others' bottom
        (y - hh, lambda o: o[1] + o[3], "h"),  # bottom vs others' top
    ]
    for face, other_face, axis in faces:
        lo, hi = (y - hh, y + hh) if axis == "v" else (x - hw, x + hw)
        ivs = []
        for o in others:
            if abs(other_face(o) - face) < TOL:
                olo, ohi = (
                    (o[1] - o[3], o[1] + o[3])
                    if axis == "v"
                    else (o[0] - o[2], o[0] + o[2])
                )
                ivs.append((max(lo, olo), min(hi, ohi)))
        if _covered(ivs, lo, hi):
            return True
    return False


def union_ok(boxes: list[Rect]) -> bool:
    u = unary_union([shp(b) for b in boxes])
    return u.geom_type == "Polygon" and len(u.interiors) == 0


def config_valid(boxes: list[Rect]) -> bool:
    """boxes[0] is the anchor on the node; every other piece must be fully
    seated against the rest, and the union must be hole-free."""
    return union_ok(boxes) and all(
        fully_supported(boxes[i], boxes[:i] + boxes[i + 1 :])
        for i in range(1, len(boxes))
    )


# ---------------------------------------------------------------- candidates


def union_segments(union_poly: Polygon) -> list[Segment]:
    """Exterior edges of the union as (p1, p2, outward normal)."""
    poly = orient(union_poly, 1.0)  # CCW -> outward is right of travel
    coords = list(poly.exterior.coords)
    segs = []
    for (x1, y1), (x2, y2) in pairwise(coords):
        dx, dy = x2 - x1, y2 - y1
        length = abs(dx) + abs(dy)  # axis-aligned
        if length < TOL:
            continue
        ux, uy = dx / length, dy / length
        segs.append(((x1, y1), (x2, y2), uy, -ux))
    return segs


def rect_segments(b: Rect) -> list[Segment]:
    x, y, hw, hh = b
    return [
        ((x - hw, y - hh), (x + hw, y - hh), 0.0, -1.0),  # bottom
        ((x + hw, y - hh), (x + hw, y + hh), 1.0, 0.0),  # right
        ((x + hw, y + hh), (x - hw, y + hh), 0.0, 1.0),  # top
        ((x - hw, y + hh), (x - hw, y - hh), -1.0, 0.0),  # left
    ]


def seg_candidates(seg: Segment, area: float) -> list[Rect]:
    """Rectangles of the given area seated flush on a boundary segment.
    Seated widths: squarest, both ratio extremes, and the segment length
    itself (clamped) -- the last one closes notches exactly."""
    (p1, p2, nx, ny) = seg
    length = abs(p2[0] - p1[0]) + abs(p2[1] - p1[1])
    w_lo, w_hi = math.sqrt(area / RATIO), math.sqrt(area * RATIO)
    widths = {w_lo, math.sqrt(area), w_hi, min(max(length, w_lo), w_hi)}
    ux, uy = (p2[0] - p1[0]) / length, (p2[1] - p1[1]) / length
    cands = []
    for w in widths:
        d = area / w  # extent outward from the segment
        for t in (w / 2, length - w / 2, length / 2):
            cx = p1[0] + ux * t + nx * d / 2
            cy = p1[1] + uy * t + ny * d / 2
            hw, hh = (w / 2, d / 2) if abs(ux) > _AXIS_ALIGNED_RATIO else (d / 2, w / 2)
            cands.append((cx, cy, hw, hh))
    return cands


def all_candidates(union_poly: Polygon, placed: list[Rect], area: float) -> list[Rect]:
    segs = union_segments(union_poly)
    for b in placed:
        segs += rect_segments(b)
    seen: dict[tuple[float, ...], Rect] = {}
    for seg in segs:
        for cand in seg_candidates(seg, area):
            key = tuple(round(v, 6) for v in cand)
            seen.setdefault(key, cand)  # rounded key, exact coordinates
    return list(seen.values())


# ---------------------------------------------------------------- packing


def pack(  # noqa: PLR0912 (ported verbatim from zygon's packing algorithm; splitting it risks a placement drift)
    areas: list[float], refine_passes: int = 2
) -> list[Rect]:
    """Pack rectangles of the given areas flush around the origin,
    minimizing sum ||center||^2. areas must be non-increasing so
    placed[i] corresponds to areas[i]. Returns list of (cx, cy, hw, hh)."""
    if any(a2 > a1 + TOL for a1, a2 in pairwise(areas)):
        msg = "areas must be sorted non-increasing"
        raise ValueError(msg)
    h0 = math.sqrt(areas[0]) / 2
    placed: list[Rect] = [(0.0, 0.0, h0, h0)]
    union_poly = shp(placed[0])

    for area in areas[1:]:
        all_corners = [p for b in placed for p in corners(b)]
        scored: list[tuple[tuple[float, float], Rect]] = []
        for cand in all_candidates(union_poly, placed, area):
            if any(overlaps(cand, b) for b in placed):
                continue
            if not fully_supported(cand, placed):
                continue
            d2 = cand[0] ** 2 + cand[1] ** 2
            ha = hull_area(all_corners + corners(cand))
            scored.append(((round(d2, 9), round(ha, 9)), cand))
        best = None
        for _, cand in sorted(scored):  # lazy shapely check, closest first
            new_union = union_poly.union(shp(cand))
            if new_union.geom_type == "Polygon" and len(new_union.interiors) == 0:
                best, union_poly = cand, new_union
                break
        if best is None:
            msg = f"no admissible flush position for area {area}"
            raise RuntimeError(msg)
        placed.append(best)

    for _ in range(refine_passes):
        for i in range(1, len(placed)):
            others = placed[:i] + placed[i + 1 :]
            area = 4 * placed[i][2] * placed[i][3]
            cur_d2 = placed[i][0] ** 2 + placed[i][1] ** 2
            others_union = unary_union([shp(b) for b in others])
            if others_union.geom_type != "Polygon":
                continue  # this piece bridges the rest; leave it alone
            scored_i: list[tuple[float, Rect]] = []
            for cand in all_candidates(others_union, others, area):
                if any(overlaps(cand, b) for b in others):
                    continue
                d2 = cand[0] ** 2 + cand[1] ** 2
                if d2 >= cur_d2 - 1e-9:
                    continue
                if not fully_supported(cand, others):
                    continue
                scored_i.append((round(d2, 9), cand))
            for _, cand in sorted(scored_i):
                if config_valid([*others, cand]):
                    placed[i] = cand
                    break

    return placed


def pack_safe(areas: list[float], refine_passes: int = 2) -> list[Rect]:
    """pack() with a never-fails fallback: if the greedy packer finds no
    admissible flush position (rare degenerate area lists), fall back to a
    plain column of squares stacked downward from the anchor -- ugly but
    valid, and the map still renders."""
    try:
        return pack(areas, refine_passes=refine_passes)
    except RuntimeError:
        placed = []
        y = 0.0
        for a in areas:
            h = math.sqrt(a) / 2
            placed.append((0.0, y - h, h, h))
            y -= 2 * h
        return placed
