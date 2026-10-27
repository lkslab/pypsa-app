"""The map context of a window from OpenStreetMap: coast and water, forest,
built-up land, rivers, roads, rail, borders and towns.

Read from a pinned OpenMapTiles vector tile build (`settings.osm_tiles_url`),
one zoom per window scale, decoded tile by tile, clipped to the window, merged
per role and simplified to the card's pixel, so the same layers read at
continent, country and region scale. Tiles are cached on disk under the app's
data dir. A tile server that cannot be reached leaves a map without context,
never a failed chart: `context_for` returns None and the caller says so.
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import numpy as np
import shapely
from mapbox_vector_tile.decoder import TileData

from pypsa_app.backend.services.charts.compilers.polygons import (
    MapContext,
    Place,
    Window,
)
from pypsa_app.backend.services.charts.inputs.forest import CREDIT as FOREST_CREDIT
from pypsa_app.backend.services.charts.inputs.forest import forest
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

__all__ = [
    "CREDIT",
    "OFFLINE_NOTE",
    "USER_AGENT",
    "DiskTileStore",
    "MemoryTileStore",
    "TileStore",
    "context_for",
    "default_store",
    "tile_cache_dir",
    "tiles_for",
    "zoom_for",
]

log = logging.getLogger(__name__)

USER_AGENT = "pypsa-app resource maps (https://github.com/lkslab/pypsa-app)"
# The note a spec carries when the tile server could not be reached; such a
# spec is drawn bare and never cached.
OFFLINE_NOTE = "drawn without map context: the tile server was not reachable"
# The tiles are OpenMapTiles' schema over OpenStreetMap data, served by
# OpenFreeMap: the ODbL and OpenFreeMap ask all three credited on the map.
CREDIT = "OpenFreeMap © OpenMapTiles © OpenStreetMap contributors"
_TIMEOUT = 10.0
_WORKERS = 8
# More tiles than this and the window steps one zoom out.
_MAX_TILES = 100
# The window widths (degrees) at which a scale starts, and its zoom.
_ZOOMS: tuple[tuple[float, int], ...] = ((15.0, 5), (6.0, 7), (0.0, 9))
_MIN_ZOOM = 3
_MAX_LAT = 85.0511
_DECIMALS = 4

Properties = dict[str, Any]
Pick = "Callable[[Properties], bool]"


def _by_class(*classes: str) -> Callable[[Properties], bool]:
    kept = frozenset(classes)
    return lambda props: props.get("class") in kept


def _rail(props: Properties) -> bool:
    return props.get("class") == "rail" and props.get("subclass") in (None, "rail")


def _border(level: int) -> Callable[[Properties], bool]:
    return lambda props: props.get("admin_level") == level and not props.get("maritime")


# Which tile layer, picked how, each role draws (OpenMapTiles schema).
_AREAS: dict[str, tuple[str, Callable[[Properties], bool]]] = {
    "water": ("water", _by_class("ocean", "lake", "river", "pond", "dock")),
    "forest": ("landcover", _by_class("wood")),
    "builtUp": (
        "landuse",
        _by_class(
            "residential",
            "suburb",
            "neighbourhood",
            "quarter",
            "industrial",
            "commercial",
            "retail",
        ),
    ),
}
# The sea alone, whose edge is the coast: the borders stop at the shore.
_OCEAN = ("water", _by_class("ocean"))
_LINES: dict[str, tuple[str, Callable[[Properties], bool]]] = {
    "river": ("waterway", _by_class("river", "canal")),
    "trunk": ("transportation", _by_class("trunk", "primary")),
    "motorway": ("transportation", _by_class("motorway")),
    "rail": ("transportation", _rail),
    "stateBorder": ("boundary", _border(4)),
    "countryBorder": ("boundary", _border(2)),
}
# The lines each scale draws: a region every road and the rail, a country its
# motorways and state borders, the continent its rivers and country borders.
_LINES_AT: dict[int, frozenset[str]] = {
    9: frozenset(_LINES),
    7: frozenset({"river", "motorway", "stateBorder", "countryBorder"}),
    5: frozenset({"river", "countryBorder"}),
}
# How fine the areas are drawn per scale: the simplification tolerance and the
# smallest part kept, in card pixels. A country's forests are a texture, not
# a thousand copses.
# No area role carries more vertices than this; it is coarsened in steps up to
# a tolerance of this many pixels.
_MAX_AREA_VERTICES = 20_000
_MAX_AREA_TOLERANCE = 4.0
_COARSEN = 1.6
_AREA_DETAIL_AT: dict[int, tuple[float, float]] = {
    9: (0.5, 4.0),
    7: (1.2, 10.0),
    5: (1.2, 10.0),
}
# The feature keys the picks and labels read.
_KEYS = frozenset(
    {
        "class",
        "subclass",
        "admin_level",
        "maritime",
        "name",
        "name:latin",
        "rank",
        "capital",
    }
)
# The towns worth a label per zoom: (class, the lowest rank kept; rank 1 is the
# most important). A city with no rank is kept, and so is a country's capital.
# The continent names no town: its sites and borders are the story.
_PLACES: dict[int, tuple[tuple[str, int], ...]] = {
    5: (),
    7: (("city", 9),),
    9: (("city", 99), ("town", 11)),
}
# No map labels more towns than this; the weightiest stay, and none closer
# than this many card pixels to a weightier one.
_MAX_PLACES_AT: dict[int, int] = {5: 0, 7: 28, 9: 32}
# The tiles carry land cover from this zoom; below it the forests come from
# the bundled mask (`inputs/forest.py`).
_LANDCOVER_ZOOM = 7
_PLACE_SPACING = 44.0
# A labelled context (a map whose data is translucent regions, not marks) is a
# place at every scale: the continent too names its capitals and major
# cities, at most this many. Its motorways stay off: across a continent they
# are a mesh, not a landmark.
_LABELLED_PLACES: tuple[tuple[str, int], ...] = (("city", 4),)
# Confined to the countries a map is about (`within`), a labelled continent
# reaches one step further down, to the regional cities: France gets Marseille
# and Bordeaux beside Paris and Lyon, not London and Milano across its borders.
_FOCUSED_PLACES: tuple[tuple[str, int], ...] = (("city", 6),)
_LABELLED_MAX_PLACES = 16
_COUNTRY_CAPITAL = 2


class TileStore(Protocol):
    """Where tiles come from: bytes, `b""` for a tile that does not exist,
    None when the store cannot say (the server is unreachable)."""

    def tile(self, z: int, x: int, y: int) -> bytes | None: ...


class MemoryTileStore:
    """Tiles held in memory: tests and gallery cases."""

    def __init__(self, tiles: Mapping[tuple[int, int, int], bytes]) -> None:
        self._tiles = dict(tiles)

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        return self._tiles.get((z, x, y), b"")


class DiskTileStore:
    """Tiles fetched from `url` (`{url}/{z}/{x}/{y}.pbf`) and kept under `root`;
    a 404 is kept as an empty file so it is asked once."""

    def __init__(self, root: Path, url: str) -> None:
        self._root = root
        self._url = url.rstrip("/")
        self._client = httpx.Client(
            timeout=_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        path = self._root / str(z) / str(x) / f"{y}.pbf"
        if path.is_file():
            return path.read_bytes()
        url = f"{self._url}/{z}/{x}/{y}.pbf"
        try:
            response = self._client.get(url)
        except httpx.HTTPError:
            log.warning("tile fetch failed", extra={"url": url}, exc_info=True)
            return None
        if response.status_code == httpx.codes.NOT_FOUND:
            data = b""
        elif response.is_success:
            data = response.content
        else:
            log.warning(
                "tile fetch refused",
                extra={"url": url, "status": response.status_code},
            )
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        partial.write_bytes(data)
        partial.replace(path)
        return data


def tile_cache_dir(url: str) -> Path:
    """Where the tiles of `url`'s build are kept: a folder named by the build."""
    build = re.sub(r"[^A-Za-z0-9_.-]", "_", url.rstrip("/").rsplit("/", 1)[-1])
    return settings.data_dir_path / "cache" / "osm-tiles" / build


def default_store() -> TileStore | None:
    """The app's tile store, None when the setting leaves the maps bare."""
    url = settings.osm_tiles_url.strip()
    if not url:
        return None
    return DiskTileStore(tile_cache_dir(url), url)


def _tile_x(lon: float, zoom: int) -> int:
    return int((lon + 180.0) / 360.0 * 2**zoom)


def _tile_y(lat: float, zoom: int) -> int:
    rad = math.radians(max(-_MAX_LAT, min(_MAX_LAT, lat)))
    inner = math.tan(rad) + 1.0 / math.cos(rad)
    return int((1.0 - math.log(inner) / math.pi) / 2.0 * 2**zoom)


def _lon_of(x: float, zoom: int) -> float:
    return x / 2.0**zoom * 360.0 - 180.0


def _lat_of(y: float, zoom: int) -> float:
    merc = math.pi - 2.0 * math.pi * y / 2**zoom
    return float(math.degrees(math.atan(math.sinh(merc))))


def tiles_for(window: Window, zoom: int) -> list[tuple[int, int]]:
    """The `(x, y)` tiles covering `window` at `zoom`."""
    last = 2**zoom - 1
    xs = range(
        max(0, _tile_x(window.west, zoom)), min(last, _tile_x(window.east, zoom)) + 1
    )
    ys = range(
        max(0, _tile_y(window.north, zoom)),
        min(last, _tile_y(window.south, zoom)) + 1,
    )
    return [(x, y) for x in xs for y in ys]


def zoom_for(window: Window) -> int:
    """The zoom a window reads at: region, country or continent, stepping out
    while the window would take more tiles than `_MAX_TILES`."""
    zoom = next(z for width, z in _ZOOMS if window.width >= width)
    while zoom > _MIN_ZOOM and len(tiles_for(window, zoom)) > _MAX_TILES:
        zoom -= 1
    return zoom


def _at_scale[T](table: dict[int, T], zoom: int) -> T:
    """The table's entry for `zoom`'s scale: the nearest key at or below it."""
    return table[max((z for z in table if z <= zoom), default=min(table))]


@dataclass(frozen=True)
class _Box:
    west: float
    south: float
    east: float
    north: float

    def holds(self, lon: float, lat: float) -> bool:
        return self.west <= lon <= self.east and self.south <= lat <= self.north


class _Tile:
    """One decoded tile: its features by layer, in lon/lat, clipped to `box`.

    Reads the protobuf layers directly so a layer's geometry is parsed only
    for the features picked: a z9 tile carries tens of thousands of farmland
    patches the map never draws.
    """

    def __init__(self, data: bytes, zoom: int, x: int, y: int, box: _Box) -> None:
        self._data = TileData(data, default_options={"y_coord_down": True})
        self._zoom, self._x, self._y, self._box = zoom, x, y, box

    def _convert(self, extent: int) -> Callable[[Any], Any]:
        n = 2**self._zoom
        x, y = self._x, self._y

        def convert(coords: Any) -> Any:
            tx = x + coords[:, 0] / extent
            ty = y + coords[:, 1] / extent
            lon = tx / n * 360.0 - 180.0
            lat = np.degrees(np.arctan(np.sinh(np.pi - 2.0 * np.pi * ty / n)))
            return np.column_stack([lon, lat])

        return convert

    def _picked(
        self, layer: str, pick: Callable[[Properties], bool]
    ) -> Iterator[tuple[Properties, Any]]:
        for found in self._data.tile.layers:
            if found.name != layer:
                continue
            convert = self._convert(found.extent)
            keys, values = found.keys, found.values
            # only the keys a pick or a label reads: a z9 tile tags tens of
            # thousands of features, each with a dozen keys
            wanted = {i for i, key in enumerate(keys) if key in _KEYS}
            for feature in found.features:
                tags = feature.tags
                props = {
                    keys[k]: self._data.parse_value(values[v])
                    for k, v in zip(tags[::2], tags[1::2], strict=True)
                    if k in wanted
                }
                if not pick(props):
                    continue
                geojson = self._data.parse_geometry(
                    geom=feature.geometry,
                    ftype=feature.type,
                    extent=found.extent,
                    y_coord_down=True,
                    transformer=None,
                )
                yield props, shapely.transform(shapely.geometry.shape(geojson), convert)

    def geometries(
        self, layer: str, pick: Callable[[Properties], bool], tolerance: float
    ) -> list[Any]:
        """The picked features' geometries inside the box, simplified to `tolerance`."""
        found: list[Any] = []
        b = self._box
        for _, geometry in self._picked(layer, pick):
            try:
                valid = (
                    shapely.make_valid(geometry)
                    if geometry.geom_type in ("Polygon", "MultiPolygon")
                    else geometry
                )
                clipped = shapely.clip_by_rect(valid, b.west, b.south, b.east, b.north)
            except shapely.errors.GEOSException:
                # a degenerate ring in the tile (three points): nothing to draw
                continue
            if clipped.is_empty:
                continue
            # simplified now, feature by feature: merging a window's thousand
            # water polygons at tile resolution costs seconds, at the card's
            # pixel a fraction of one
            found.append(shapely.simplify(clipped, tolerance, preserve_topology=True))
        return found

    def places(self, kept: tuple[tuple[str, int], ...]) -> Iterator[Place]:
        def pick(props: Properties) -> bool:
            if not props.get("name"):
                return False
            rank = props.get("rank")
            if (
                props.get("class") == "city"
                and props.get("capital") == _COUNTRY_CAPITAL
            ):
                return True
            return any(
                props.get("class") == kind and (rank is None or int(rank) <= lowest)
                for kind, lowest in kept
            )

        for props, point in self._picked("place", pick):
            if point.geom_type == "Point" and self._box.holds(point.x, point.y):
                # the Latin spelling where the local one is in another script
                name = str(props.get("name:latin") or props["name"]).strip()
                rank = props.get("rank")
                yield Place(
                    name,
                    point.x,
                    point.y,
                    city=props.get("class") == "city",
                    rank=int(rank) if rank is not None else None,
                    capital=props.get("capital") == _COUNTRY_CAPITAL,
                )


@dataclass
class _Found:
    """What one tile contributes, by role."""

    areas: dict[str, list[Any]] = field(default_factory=dict)
    lines: dict[str, list[Any]] = field(default_factory=dict)
    ocean: list[Any] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)


class _Collector:
    """Gathers one window's features over its tiles, then merges per role."""

    def __init__(
        self,
        window: Window,
        zoom: int,
        pixels: int,
        *,
        labelled: bool = False,
        within: Any = None,
    ) -> None:
        self._window = window
        self._zoom = zoom
        continent = _FOCUSED_PLACES if within is not None else _LABELLED_PLACES
        self._kept = _at_scale(_PLACES, zoom) or (continent if labelled else ())
        self._within = within
        self._limit = max(
            _at_scale(_MAX_PLACES_AT, zoom), _LABELLED_MAX_PLACES if labelled else 0
        )
        pixel = window.width / pixels
        self._pixel = pixel
        self._tolerance = pixel / 2
        area_tolerance, smallest = _at_scale(_AREA_DETAIL_AT, zoom)
        self._area_tolerance = area_tolerance * pixel
        self._min_area = (smallest * pixel) ** 2
        self._min_length = 4 * pixel
        self._areas: dict[str, list[Any]] = defaultdict(list)
        self._lines: dict[str, list[Any]] = defaultdict(list)
        self._ocean: list[Any] = []
        self._places: dict[str, Place] = {}
        self._line_roles = [r for r in _LINES if r in _at_scale(_LINES_AT, zoom)]

    def _box(self, x: int, y: int) -> _Box | None:
        w, z = self._window, self._zoom
        box = _Box(
            max(w.west, _lon_of(x, z)),
            max(w.south, _lat_of(y + 1, z)),
            min(w.east, _lon_of(x + 1, z)),
            min(w.north, _lat_of(y, z)),
        )
        return box if box.west < box.east and box.south < box.north else None

    def read(self, x: int, y: int, data: bytes) -> _Found:
        """One tile's features by role; safe to run in a worker thread."""
        found = _Found()
        box = self._box(x, y)
        if box is None:
            return found
        tile = _Tile(data, self._zoom, x, y, box)
        for role, (layer, pick) in _AREAS.items():
            found.areas[role] = tile.geometries(layer, pick, self._area_tolerance)
        # unsimplified: two tiles' pieces must meet exactly, or the seam between
        # them shows up as a hairline of coast across the open sea
        found.ocean = tile.geometries(*_OCEAN, 0.0)
        for role in self._line_roles:
            layer, pick = _LINES[role]
            found.lines[role] = tile.geometries(layer, pick, self._tolerance)
        found.places = list(tile.places(self._kept)) if self._kept else []
        return found

    def add(self, found: _Found) -> None:
        for role, geometries in found.areas.items():
            self._areas[role].extend(geometries)
        self._ocean.extend(found.ocean)
        for role, geometries in found.lines.items():
            self._lines[role].extend(geometries)
        # a town in two tiles' buffers is one town
        for place in found.places:
            self._places.setdefault(place.name, place)

    def _area(self, geometries: list[Any]) -> dict[str, Any] | None:
        parts = [
            p
            for g in geometries
            for p in shapely.get_parts(g)
            if p.geom_type == "Polygon"
        ]
        if not parts:
            return None
        merged = shapely.union_all(shapely.make_valid(np.asarray(parts, dtype=object)))
        tolerance = self._area_tolerance
        merged = shapely.simplify(merged, tolerance, preserve_topology=True)
        # a wooded region's edges are fractal: coarsen until the role fits its budget
        while (
            shapely.get_num_coordinates(merged) > _MAX_AREA_VERTICES
            and tolerance < _MAX_AREA_TOLERANCE * self._pixel
        ):
            tolerance *= _COARSEN
            merged = shapely.simplify(merged, tolerance, preserve_topology=True)
        kept = [
            p
            for p in shapely.get_parts(merged)
            if p.geom_type == "Polygon" and p.area >= self._min_area
        ]
        if not kept:
            return None
        geometry = shapely.multipolygons(kept) if len(kept) > 1 else kept[0]
        geometry = shapely.set_precision(geometry, 10**-_DECIMALS, mode="pointwise")
        return dict(shapely.geometry.mapping(geometry))

    def _polylines(self, geometries: list[Any]) -> list[list[list[float]]]:
        parts = [
            p
            for g in geometries
            for p in shapely.get_parts(g)
            if p.geom_type == "LineString"
        ]
        if not parts:
            return []
        # union nodes the overlaps between tiles, line_merge joins the pieces
        merged = shapely.line_merge(shapely.union_all(parts))
        merged = shapely.simplify(merged, self._tolerance, preserve_topology=False)
        lines: list[list[list[float]]] = []
        for part in shapely.get_parts(merged):
            if part.geom_type != "LineString" or part.length < self._min_length:
                continue
            coords = shapely.get_coordinates(part).round(_DECIMALS).tolist()
            if len(coords) > 1:
                lines.append(coords)
        return lines

    def _spread(self, ordered: list[Place]) -> list[Place]:
        """The weightiest places, each clear of the ones kept before it, up
        to the scale's count."""
        limit = self._limit
        # a degree of latitude is a degree of longitude over the window's aspect
        lon_px, lat_px = self._pixel, self._pixel * self._window.aspect_scale
        kept: list[Place] = []
        for place in ordered:
            if len(kept) >= limit:
                break
            if all(
                math.hypot((place.lon - k.lon) / lon_px, (place.lat - k.lat) / lat_px)
                >= _PLACE_SPACING
                for k in kept
            ):
                kept.append(place)
        return kept

    def _coast(self) -> list[Any]:
        """The sea's edge inside the window: the merged ocean's boundary less
        the window frame it was clipped to."""
        parts = [
            p
            for g in self._ocean
            for p in shapely.get_parts(g)
            if p.geom_type == "Polygon"
        ]
        if not parts:
            return []
        sea = shapely.union_all(shapely.make_valid(np.asarray(parts, dtype=object)))
        w = self._window
        frame = shapely.box(w.west, w.south, w.east, w.north).exterior
        edge = shapely.boundary(sea).difference(frame.buffer(2 * self._tolerance))
        return [edge] if not edge.is_empty else []

    def context(self, tiles: int) -> MapContext:
        sources = [CREDIT]
        if self._zoom < _LANDCOVER_ZOOM and (bundled := forest(self._window)):
            self._areas["forest"].append(bundled)
            sources.append(FOREST_CREDIT)
        areas = {
            role: geometry
            for role, found in self._areas.items()
            if (geometry := self._area(found)) is not None
        }
        lines = {
            role: polylines
            for role, found in self._lines.items()
            if (polylines := self._polylines(found))
        }
        if coast := self._polylines(self._coast()):
            lines["coast"] = coast
        candidates = list(self._places.values())
        if self._within is not None and candidates:
            inside = shapely.contains_xy(
                self._within,
                [p.lon for p in candidates],
                [p.lat for p in candidates],
            )
            candidates = [p for p, kept in zip(candidates, inside, strict=True) if kept]
        places = self._spread(sorted(candidates, key=Place.order))
        return MapContext(
            zoom=self._zoom,
            tiles=tiles,
            areas=areas,
            lines=lines,
            places=places,
            credits=tuple(sources),
        )


def context_for(
    window: Window,
    store: TileStore,
    *,
    pixels: int = 704,
    labelled: bool = False,
    within: Any = None,
) -> MapContext | None:
    """The context of `window` from `store`, fitted to a card `pixels` wide,
    `labelled` naming cities at every scale, only those inside the geometry
    `within` when one is given; None when any tile could not be had."""
    zoom = zoom_for(window)
    coords = tiles_for(window, zoom)
    workers = max(1, min(_WORKERS, len(coords)))
    collector = _Collector(window, zoom, pixels, labelled=labelled, within=within)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        blobs = list(pool.map(lambda c: store.tile(zoom, c[0], c[1]), coords))
        if any(blob is None for blob in blobs):
            return None
        # decoding and clipping release the GIL in GEOS and protobuf: read in parallel
        present = [(c, b) for c, b in zip(coords, blobs, strict=True) if b]
        for found in pool.map(
            lambda cb: collector.read(cb[0][0], cb[0][1], cb[1]), present
        ):
            collector.add(found)
    return collector.context(len(present))
