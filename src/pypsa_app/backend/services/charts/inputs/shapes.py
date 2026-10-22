"""A run's shapes fitted to a map window: its countries, its model regions.

pypsa-eur writes the country shapes and one polygon per model bus
(`onshore_regions.geojson`, `offshore_regions.geojson`, named by the bus).
Every map clips them to its window, simplifies them to half a pixel of the
card and rounds the coordinates, so a spec carries no more detail than it can
draw. A map that colours the model regions by a value (`compilers/polygons.py`
`Choropleth`) takes them from `model_regions`, keyed by the bus name the
run's per-bus data uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import geopandas as gpd
import numpy as np
import shapely

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = [
    "COUNTRY_NAMES",
    "feature",
    "fit",
    "fitted_features",
    "model_regions",
    "outline",
    "read_shapes",
    "region_areas",
    "region_title",
]

# Simplification: half a pixel at the card width, in the window's degrees.
_PIXELS = 704 * 2
_DECIMALS = 4
_WGS84 = 4326
_EQUAL_AREA = 3035

# The countries pypsa-eur models, by the ISO code its bus names start with.
COUNTRY_NAMES: Final[dict[str, str]] = {
    "AL": "Albania",
    "AT": "Austria",
    "BA": "Bosnia and Herzegovina",
    "BE": "Belgium",
    "BG": "Bulgaria",
    "CH": "Switzerland",
    "CZ": "Czechia",
    "DE": "Germany",
    "DK": "Denmark",
    "EE": "Estonia",
    "ES": "Spain",
    "FI": "Finland",
    "FR": "France",
    "GB": "Great Britain",
    "GR": "Greece",
    "HR": "Croatia",
    "HU": "Hungary",
    "IE": "Ireland",
    "IT": "Italy",
    "LT": "Lithuania",
    "LU": "Luxembourg",
    "LV": "Latvia",
    "ME": "Montenegro",
    "MD": "Moldova",
    "MK": "North Macedonia",
    "NL": "Netherlands",
    "NO": "Norway",
    "PL": "Poland",
    "PT": "Portugal",
    "RO": "Romania",
    "RS": "Serbia",
    "SE": "Sweden",
    "SI": "Slovenia",
    "SK": "Slovakia",
    "UA": "Ukraine",
    "XK": "Kosovo",
}


def read_shapes(path: Path) -> gpd.GeoDataFrame:
    """A shapes file in lon/lat."""
    frame = gpd.read_file(path)
    if frame.crs is not None and frame.crs.to_epsg() != _WGS84:
        frame = frame.to_crs(_WGS84)
    return frame


def _polygonal(geometry: Any) -> Any:
    """Only the polygon parts of a clipped geometry, or None when nothing is left."""
    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    parts = [
        p
        for p in shapely.get_parts(geometry)
        if p.geom_type in ("Polygon", "MultiPolygon")
    ]
    return shapely.union_all(parts) if parts else None


def fit(geometries: Any, window: Window) -> tuple[list[Any], float]:
    """Each geometry clipped to the window and simplified to the card's pixel,
    None where nothing of it is inside; and the tolerance used."""
    tolerance = round((window.east - window.west) / _PIXELS, 5)
    # digitised inputs carry self-touching rings; GEOS refuses to clip or merge those
    valid = shapely.make_valid(np.asarray(geometries, dtype=object))
    clipped = shapely.clip_by_rect(
        valid,
        window.west,
        window.south,
        window.east,
        window.north,
    )
    simplified = shapely.simplify(clipped, tolerance, preserve_topology=True)
    rounded = shapely.set_precision(simplified, 10**-_DECIMALS, mode="pointwise")
    return [_polygonal(g) for g in rounded], tolerance


def feature(name: str, geometry: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": shapely.geometry.mapping(geometry),
    }


def fitted_features(
    names: Any, geometries: Any, window: Window
) -> list[dict[str, Any]]:
    fitted, _ = fit(geometries, window)
    return [
        feature(str(name), g)
        for name, g in zip(names, fitted, strict=True)
        if g is not None
    ]


def outline(path: Path, window: Window) -> list[dict[str, Any]]:
    """The run's shapes fitted to the window."""
    shapes = read_shapes(path)
    return fitted_features(
        shapes["name"].astype(str), shapes.geometry.to_numpy(), window
    )


def model_regions(path: Path, window: Window) -> dict[str, Any]:
    """The model regions of a regions file, bus name to its geometry fitted
    to the window; regions wholly outside it are left out."""
    shapes = read_shapes(path)
    fitted, _ = fit(shapes.geometry.to_numpy(), window)
    return {
        str(name): g
        for name, g in zip(shapes["name"].astype(str), fitted, strict=True)
        if g is not None
    }


def region_areas(path: Path) -> dict[str, float]:
    """Each model region's whole area in km², window or not."""
    shapes = read_shapes(path)
    areas = shapes.geometry.to_crs(_EQUAL_AREA).area / 1e6
    return {
        str(name): float(a)
        for name, a in zip(shapes["name"].astype(str), areas, strict=True)
    }


def region_title(bus: str) -> str:
    """How a tooltip names a model region: its country, then the bus."""
    country = COUNTRY_NAMES.get(bus[:2])
    return f"{country} ({bus})" if country else bus
