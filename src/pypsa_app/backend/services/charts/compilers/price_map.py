"""A network's prices on a map: one region per site, filled by its price.

A network record carries its buses' points, not the model's own region
shapes, so a site's region is drawn around it: its Voronoi cell among the
sites (on the window's aspect, so a degree east and north weigh as on the
card), on the land of the countries the sites stand in. With a map context
the sea and lakes are cut from it, so the coast is OSM's; without one the
bundled countries are the ground. The regions are a choropleth
(`polygons.Choropleth`): filled by their price band, parted on seams of the
card ground, each price printed where its region has room, translucent
enough for the OSM context beneath to read through.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from pypsa_app.backend.services.charts.compilers.geo import world_countries
from pypsa_app.backend.services.charts.compilers.network_map import map_window
from pypsa_app.backend.services.charts.compilers.polygons import (
    Bands,
    Choropleth,
    Ground,
    Region,
    Window,
    polygons,
    window_ground,
)
from pypsa_app.backend.services.charts.inputs.cells import quantile_bands
from pypsa_app.backend.services.charts.inputs.shapes import fitted_features

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.compilers.axes import Drawn
    from pypsa_app.backend.services.charts.compilers.polygons import MapContext

# A site no country outline holds (a small island state) reaches this many
# typical site gaps (the median nearest-neighbour distance) at most; a held
# site's region fills its Voronoi cell within the countries, as a model's
# own regions cover the land.
_REACH = 2.5
# A site off every outline is held by the nearest country within this many
# degrees (Natural Earth 110m is coarse: a coastal bus can sit just off it).
_HOLD = 0.3
# With a context the countries grow by this many degrees before the sea is
# cut from them, so OSM's coast, not the coarse outline, bounds the land.
_COAST_PAD = 0.4
# The seam between regions, px.
_SEAM = 0.8
# The regions let the land cover, rivers and roads show through, and the
# cities keep their names over them, so the map reads as a place.
_OPACITY = 0.62
# The window is the regions' extent and a slim margin: a share of it, at least
# these degrees; the first pass draws them in the sites' countries plus this.
_FIT_SHARE = 0.03
_FIT_MIN = (0.4, 0.3)
_FIRST_MARGIN = 1.0
_PLACE_TIER = 2


@dataclass(frozen=True)
class PricedSite:
    """A site on the map: its name, position and mean price (None: no price)."""

    name: str
    lon: float
    lat: float
    price: float | None


def _country_of(lon: float, lat: float) -> int | None:
    """The country a point stands in (its index in `world_countries`), else
    the nearest within `_HOLD` degrees (the 110m outline is coarse at the
    coast), else None."""
    point = shapely.Point(lon, lat)
    near = [
        (g.distance(point), i) for i, (_iso, _name, g) in enumerate(world_countries())
    ]
    distance, index = min(near)
    return index if distance <= _HOLD else None


def _padded(index: int) -> Any:
    """A country grown by `_COAST_PAD` where no other country is: its coarse
    coast reaches past the real one, which the sea then cuts back."""
    countries = world_countries()
    own = countries[index][2]
    grown = own.buffer(_COAST_PAD)
    others = [g for i, (_iso, _name, g) in enumerate(countries) if i != index]
    near = [g for g in others if g.intersects(grown)]
    return grown.difference(shapely.union_all(near)) if near else grown


def _water(context: MapContext | None) -> Any:
    area = None if context is None else context.areas.get("water")
    return None if area is None else shapely.make_valid(shapely.geometry.shape(area))


def _cells(xy: np.ndarray, box: Any) -> list[Any]:
    """Each point's Voronoi cell within `box`, in the points' order."""
    if len(xy) == 1:
        return [box]
    parts = shapely.get_parts(
        shapely.voronoi_polygons(shapely.multipoints(xy), extend_to=box)
    )
    tree = shapely.STRtree(parts)
    owner: dict[int, Any] = {}
    for i, cell in zip(
        *tree.query(shapely.points(xy), predicate="within"), strict=True
    ):
        owner.setdefault(int(i), parts[int(cell)])
    return [owner.get(i, shapely.Polygon()).intersection(box) for i in range(len(xy))]


def _reach(points: list[tuple[float, float]]) -> float:
    """`_REACH` typical site gaps (the median nearest-neighbour distance), in
    degrees: how far a region may lie from its site."""
    xy = np.array(points)
    gaps = [
        min(float(np.hypot(*(xy[i] - xy[j]))) for j in range(len(xy)) if j != i)
        for i in range(len(xy))
    ]
    return _REACH * statistics.median(gaps)


def _home_land(home: int, points: list[tuple[float, float]], reach: float) -> Any:
    """The parts of country `home` within `reach` of its sites: the outline
    holds overseas parts (French Guiana is France) no site of the model is near."""
    near = shapely.MultiPoint(points)
    parts = [
        p
        for p in shapely.get_parts(world_countries()[home][2])
        if p.distance(near) <= reach
    ]
    return shapely.union_all(parts)


def site_regions(
    sites: list[PricedSite], window: Window, context: MapContext | None
) -> dict[str, Any]:
    """Each site's region in lon/lat: its Voronoi cell among the sites of its
    country, within that country (a modelled border is a region border), or,
    for a site no country holds, among all sites within `_REACH` site gaps;
    the sea cut from every region when the context has it. A site whose
    region comes out empty has none."""
    scale = window.aspect_scale

    def squared(geometry: Any) -> Any:
        return shapely.transform(geometry, lambda p: p * [scale, 1.0])

    xy = np.array([[s.lon * scale, s.lat] for s in sites])
    box = shapely.box(
        window.west * scale, window.south, window.east * scale, window.north
    )
    water = _water(context)
    sea = None if water is None else squared(water)
    homes = [_country_of(s.lon, s.lat) for s in sites]
    reach = _reach([(s.lon, s.lat) for s in sites])
    regions: dict[int, Any] = {}
    lands: list[Any] = []
    for home in sorted({h for h in homes if h is not None}):
        members = [i for i, h in enumerate(homes) if h == home]
        own = _home_land(home, [(sites[i].lon, sites[i].lat) for i in members], reach)
        lands.append(own)
        if water is not None:
            own = _padded(home).intersection(own.buffer(_COAST_PAD))
        land = squared(own)
        for i, cell in zip(members, _cells(xy[members], box), strict=True):
            regions[i] = cell.intersection(land)
    loose = [i for i, h in enumerate(homes) if h is None]
    if loose:
        # a site off every outline (a small island state) keeps its reach, and
        # stays out of a country whose own sites share it out
        cells = _cells(xy, box)
        held = squared(shapely.union_all(lands)) if lands else None
        for i in loose:
            region = cells[i].intersection(shapely.Point(xy[i]).buffer(reach * scale))
            regions[i] = region if held is None else region.difference(held)
    out: dict[str, Any] = {}
    for i, site in enumerate(sites):
        region = regions[i]
        if sea is not None:
            region = region.difference(sea)
        if region.is_empty:
            continue
        out[site.name] = shapely.transform(region, lambda p: p / [scale, 1.0])
    return out


def regions_window(sites: list[PricedSite]) -> Window:
    """The window the sites' regions fill, not the sites: a site's region
    reaches to its country's edges, so a window around the points cuts it.
    The regions are drawn once without the sea, inside the extent of the
    sites' countries, and the window is fitted to them."""
    points = [(s.lon, s.lat) for s in sites]
    reach = _reach(points)
    homes = [_country_of(lon, lat) for lon, lat in points]
    corners = list(points)
    for home in {h for h in homes if h is not None}:
        own = [p for p, h in zip(points, homes, strict=True) if h == home]
        west, south, east, north = _home_land(home, own, reach).bounds
        corners += [(west, south), (east, north)]
    lons, lats = [c[0] for c in corners], [c[1] for c in corners]
    first = Window(
        min(lons) - _FIRST_MARGIN,
        max(-89.0, min(lats) - _FIRST_MARGIN),
        max(lons) + _FIRST_MARGIN,
        min(89.0, max(lats) + _FIRST_MARGIN),
    )
    shapes = site_regions(sites, first, None)
    if not shapes:
        return map_window(points)
    west, south, east, north = shapely.union_all(list(shapes.values())).bounds
    return map_window(
        [(west, south), (east, north)], pad_share=_FIT_SHARE, pad_min=_FIT_MIN
    )


def _ground(window: Window) -> Ground:
    """The bundled countries in the window: the land under the regions when
    no map context could be had."""
    countries = world_countries()
    return Ground(
        outline=fitted_features(
            [name for _iso, name, _g in countries],
            [g for _iso, _name, g in countries],
            window,
        )
    )


def _price_text(value: float, spread: float) -> str:
    """A region's price as printed: whole numbers unless the prices span
    less than 10, when the first decimal tells the regions apart."""
    return f"{value:,.1f}" if spread < 10 else f"{value:,.0f}"  # noqa: PLR2004


def price_map(
    sites: list[PricedSite],
    unit: str | None,
    *,
    window: Window,
    context: MapContext | None,
) -> tuple[Drawn, dict[str, Any], int]:
    """The sites' regions filled by price band inside `window`, and the maps
    to carry, and how many sites found no region."""
    shapes = site_regions(sites, window, context)
    suffix = f" {unit}" if unit else ""
    known = [s.price for s in sites if s.price is not None]
    spread = max(known) - min(known) if known else 0.0
    regions = [
        Region(
            s.name,
            shapes[s.name],
            s.price,
            (
                f"{s.name}: {s.price:,.1f}{suffix}"
                if s.price is not None
                else f"{s.name}: no price"
            ),
            _price_text(s.price, spread) if s.price is not None else "",
        )
        for s in sites
        if s.name in shapes
    ]
    priced = [r.value for r in regions if r.value is not None]
    overlays: list[Any] = [
        Choropleth(
            name="price",
            regions=regions,
            bands=Bands(
                edges=quantile_bands(priced),
                ramp="price",
                unit="",
                missing="No price" if len(priced) < len(regions) else None,
                title=f"Price{f' ({unit})' if unit else ''}",
            ),
            seam=_SEAM,
            opacity=_OPACITY,
            place_tier=_PLACE_TIER,
        )
    ]
    drawn, maps = polygons(
        [],
        window_ground(window) if context is not None else _ground(window),
        window,
        unit=unit,
        shaded=False,
        context=context,
        overlays=tuple(overlays),
    )
    return drawn, maps, len(sites) - len(regions)


__all__ = ["PricedSite", "price_map", "regions_window", "site_regions"]
