"""A synthetic vector tile store: the same simple landscape in every tile.

Each tile, at any zoom, holds a sea along its west, a forest and a built-up
block, a river and a motorway crossing it, a country border, a city and a
town. Encoded with `mapbox_vector_tile` on demand, so a test or gallery case
reads a map context without a tile server and without binary fixtures.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import mapbox_vector_tile

__all__ = ["SyntheticTileStore", "synthetic_tile"]

EXTENT = 4096


def _polygon(x0: int, y0: int, x1: int, y1: int) -> str:
    return f"POLYGON(({x0} {y0}, {x1} {y0}, {x1} {y1}, {x0} {y1}, {x0} {y0}))"


def _layer(name: str, *features: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "name": name,
        "features": [{"geometry": g, "properties": p} for g, p in features],
    }


@lru_cache(maxsize=1)
def synthetic_tile() -> bytes:
    """The one tile every coordinate serves, in tile units (y down)."""
    layers = [
        _layer(
            "water",
            (_polygon(0, 0, 1200, EXTENT), {"class": "ocean"}),
            (_polygon(2000, 2000, 2300, 2300), {"class": "lake"}),
        ),
        _layer(
            "landcover",
            (_polygon(2600, 600, 3600, 1600), {"class": "wood", "subclass": "forest"}),
            (_polygon(1300, 2600, 2400, 3900), {"class": "farmland"}),
        ),
        _layer(
            "landuse",
            (_polygon(1500, 1500, 1900, 1900), {"class": "residential"}),
            (_polygon(3000, 3000, 3200, 3200), {"class": "military"}),
        ),
        _layer(
            "waterway",
            (f"LINESTRING(1200 3800, {EXTENT} 400)", {"class": "river"}),
        ),
        _layer(
            "transportation",
            (f"LINESTRING(0 2048, {EXTENT} 2048)", {"class": "motorway"}),
            (f"LINESTRING(1400 0, 1400 {EXTENT})", {"class": "primary"}),
            (
                f"LINESTRING(0 3000, {EXTENT} 3000)",
                {"class": "rail", "subclass": "rail"},
            ),
            (f"LINESTRING(0 3400, {EXTENT} 3400)", {"class": "motorway_construction"}),
        ),
        _layer(
            "boundary",
            (f"LINESTRING(3800 0, 3800 {EXTENT})", {"admin_level": 2}),
            (f"LINESTRING(0 800, {EXTENT} 800)", {"admin_level": 4}),
            (f"LINESTRING(600 0, 600 {EXTENT})", {"admin_level": 2, "maritime": 1}),
        ),
        _layer(
            "place",
            ("POINT(1700 1700)", {"class": "city", "name": "Port", "rank": 3}),
            (
                "POINT(3500 1200)",
                {"class": "city", "name": "Capital", "rank": 1, "capital": 2},
            ),
            ("POINT(3100 2500)", {"class": "town", "name": "Mill", "rank": 7}),
            ("POINT(2800 3700)", {"class": "town", "name": "Hamlet", "rank": 14}),
            ("POINT(2200 900)", {"class": "village", "name": "Croft", "rank": 12}),
        ),
    ]
    encoded: bytes = mapbox_vector_tile.encode(
        layers, default_options={"extents": EXTENT, "y_coord_down": True}
    )
    return encoded


class SyntheticTileStore:
    """`synthetic_tile()` at every coordinate; `missing` coordinates are
    served as absent (`b""`), `broken` ones as unreachable (None)."""

    def __init__(
        self,
        *,
        missing: frozenset[tuple[int, int, int]] = frozenset(),
        broken: frozenset[tuple[int, int, int]] = frozenset(),
    ) -> None:
        self.missing = missing
        self.broken = broken
        self.asked: list[tuple[int, int, int]] = []

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        self.asked.append((z, x, y))
        if (z, x, y) in self.broken:
            return None
        if (z, x, y) in self.missing:
            return b""
        return synthetic_tile()
