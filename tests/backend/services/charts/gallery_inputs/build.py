"""Regenerate the committed gallery input files next to this script.

Run `uv run python tests/backend/services/charts/gallery_inputs/build.py`.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import rasterio
import xarray as xr
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

HERE = Path(__file__).parent

# Three regions tiling 6-12E, 47-53N.
REGIONS = {
    "north": [[6, 50], [12, 50], [12, 53], [6, 53], [6, 50]],
    "southwest": [[6, 47], [9, 47], [9, 50], [6, 50], [6, 47]],
    "southeast": [[9, 47], [12, 47], [12, 50], [9, 50], [9, 47]],
}
PLANTS = [
    # name, lon, lat, kind, mw, region
    ("Alder", 7.0, 52.0, "wind", 120.0, "north"),
    ("Birch", 9.5, 51.5, "wind", 80.0, "north"),
    ("Cedar", 11.0, 52.2, "solar", 45.0, "north"),
    ("Dune", 7.5, 48.5, "solar", 60.0, "southwest"),
    ("Elm", 8.2, 49.2, "gas", 300.0, "southwest"),
    ("Fir", 10.0, 48.2, "solar", 75.0, "southeast"),
    ("Gorse", 11.2, 49.4, "wind", 55.0, "southeast"),
    ("Heath", 10.5, 48.8, "gas", 210.0, "southeast"),
]
LINES = [
    # name, capacity, coordinates
    ("L1", 1500.0, [[7.0, 52.0], [9.5, 51.5], [11.0, 52.2]]),
    ("L2", 900.0, [[8.2, 49.2], [10.0, 48.2]]),
    ("L3", 2400.0, [[9.5, 51.5], [8.2, 49.2]]),
    ("L4", 600.0, [[10.0, 48.2], [11.2, 49.4], [11.0, 52.2]]),
]
CELLS_TIF_SIZE = 24
CELLS_TIF_PIXEL_M = 30_000
CELLS_TIF_NODATA = 255
# Class codes laid out in blocks, row-major over a 2x2 tiling of the grid.
CELLS_TIF_CODES = ((12, 21), (31, 41))


def _cells_tif(path: Path) -> None:
    """A classed raster in EPSG:3035 over the 6-12E, 47-53N area, with a nodata hole."""
    west, _, _, north = transform_bounds(
        "EPSG:4326", "EPSG:3035", 6.0, 47.0, 12.0, 53.0
    )
    size = CELLS_TIF_SIZE
    x0 = np.floor(west / 1000) * 1000
    y1 = np.floor(north / 1000) * 1000 + CELLS_TIF_PIXEL_M
    half = size // 2
    data = np.empty((size, size), dtype="uint8")
    for row, codes in enumerate(CELLS_TIF_CODES):
        for col, code in enumerate(codes):
            data[row * half : (row + 1) * half, col * half : (col + 1) * half] = code
    data[8:12, 9:13] = CELLS_TIF_NODATA
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=1,
        dtype="uint8",
        crs="EPSG:3035",
        transform=from_origin(x0, y1, CELLS_TIF_PIXEL_M, CELLS_TIF_PIXEL_M),
        nodata=CELLS_TIF_NODATA,
        compress="deflate",
    ) as dst:
        dst.write(data, 1)


TECHS = ("wind", "solar", "gas")
YEARS = (2030, 2040, 2050)
SCENARIOS = ("base", "ambitious")
COST = {"wind": 1100.0, "solar": 750.0, "gas": 700.0}
TREND = {"wind": 0.85, "solar": 0.75, "gas": 1.0}


def _collection(features: list[dict]) -> str:
    return json.dumps({"type": "FeatureCollection", "features": features}, indent=1)


def build(out: Path = HERE) -> None:
    lon = np.arange(6.5, 12.0, 1.0)
    lat = np.arange(47.5, 53.0, 1.0)
    time = np.arange(2, dtype=int)
    t, j, i = np.meshgrid(time, np.arange(lat.size), np.arange(lon.size), indexing="ij")
    wind = 0.25 + 0.05 * j + 0.02 * np.sin(i * 0.9) + 0.03 * t
    ds = xr.Dataset(
        {
            "wind": (
                ("time", "lat", "lon"),
                wind,
                {"long_name": "Wind capacity factor", "units": "1"},
            )
        },
        coords={
            "time": ("time", 2020 + time * 10, {"long_name": "Weather year"}),
            "lat": ("lat", lat, {"units": "degrees_north"}),
            "lon": ("lon", lon, {"units": "degrees_east"}),
        },
        attrs={"title": "Synthetic wind capacity factors", "source": "gallery build"},
    )
    ds.to_netcdf(out / "cells.nc")
    _cells_tif(out / "cells.tif")

    (out / "regions.geojson").write_text(
        _collection(
            [
                {
                    "type": "Feature",
                    "properties": {"region": name, "name": name.title()},
                    "geometry": {"type": "Polygon", "coordinates": [ring]},
                }
                for name, ring in REGIONS.items()
            ]
        )
        + "\n"
    )
    (out / "points.geojson").write_text(
        _collection(
            [
                {
                    "type": "Feature",
                    "properties": {"name": n, "kind": kind, "mw": mw, "region": r},
                    "geometry": {"type": "Point", "coordinates": [x, y]},
                }
                for n, x, y, kind, mw, r in PLANTS
            ]
        )
        + "\n"
    )
    (out / "lines.geojson").write_text(
        _collection(
            [
                {
                    "type": "Feature",
                    "properties": {"name": n, "capacity": cap},
                    "geometry": {"type": "LineString", "coordinates": coords},
                }
                for n, cap, coords in LINES
            ]
        )
        + "\n"
    )
    with (out / "plants.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["name", "lon", "lat", "kind", "mw", "region"])
        writer.writerows(PLANTS)
    with (out / "costs.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["scenario", "year", "technology", "cost"])
        for s_at, scenario in enumerate(SCENARIOS):
            for year in YEARS:
                for tech in TECHS:
                    steps = (year - 2030) / 10
                    cost = COST[tech] * TREND[tech] ** (steps * (1 + 0.3 * s_at))
                    writer.writerow([scenario, year, tech, round(cost, 1)])


if __name__ == "__main__":
    build()
