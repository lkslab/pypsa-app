"""The eligibility grid of a run as an image pinned to a lon/lat window.

`availability_grid_{tech}.nc` (the fork's `atlite.save_availability_grid`)
holds one uint8 cell per excluder pixel in EPSG:3035: 0 excluded, 1 open,
2 excluded by Natura 2000, 255 outside the run's regions. For a window this
reads only the block the window covers, resamples it nearest-neighbour onto a
lon/lat grid at the source resolution (so every source cell stays its own
pixel on the equirectangular map), paints open land in the map's `open`
colour, Natura 2000 as diagonal stripes of `natura`, and leaves the rest
transparent so the OSM land cover shows through. Two PNGs, for the light and
the dark theme, since an image carries its own colours.
"""

from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import xarray as xr
from PIL import Image
from pyproj import Transformer

from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = ["Raster", "availability_image"]

# The image's widest side in pixels: about three times the card's width, so
# the source cells (100 m, a few per card pixel at region scale) stay close to
# their own size on a high-density screen while the two PNGs stay under a MB.
_MAX_PIXELS = 2048
_METRES_PER_DEGREE = 111_320.0
_OPEN = 0
_NATURA = 2
_OUTSIDE = 255
_OPEN_ALPHA = 0.78
_NATURA_ALPHA = 0.9
# Hatch period and stroke in card pixels (the artifact's 5 px, 1.2 px at 45°).
_HATCH_PERIOD = 5.0
_HATCH_STROKE = 1.3
_CARD_WIDTH = 704
# The map tokens `open` and `natura` of chart-tokens.json, light and dark:
# an image cannot be themed on the client, so both are painted here.
_COLOURS = {
    "light": {"open": "#7fa0d6", "natura": "#2e6e40"},
    "dark": {"open": "#4b6fa8", "natura": "#5f9c73"},
}


@dataclass(frozen=True)
class Raster:
    """An image and the lon/lat box it fills, `light` and `dark` data URLs."""

    light: str
    dark: str
    west: float
    south: float
    east: float
    north: float
    columns: int
    rows: int
    open_share: float  # of the cells inside the run's regions
    natura_share: float


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    value = hex_colour.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _block(path: Path, window: Window) -> tuple[np.ndarray, float, float, float, str]:
    """The source cells under the window: the array, its resolution, and the
    left and top edges of its first cell in EPSG:3035."""
    with NETCDF_LOCK, xr.open_dataset(path) as ds:
        if "eligible" not in ds:
            msg = f"{path.name} holds no `eligible` grid"
            raise ChartRenderError(msg)
        res = float(ds.attrs.get("res", 0) or 0)
        xs, ys = ds["x"].to_numpy(), ds["y"].to_numpy()
        if res <= 0 and len(xs) > 1:
            res = float(abs(xs[1] - xs[0]))
        crs = str(ds.attrs.get("crs", "EPSG:3035"))
        to_metres = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        lons = np.array(
            [
                window.west,
                window.east,
                window.west,
                window.east,
                (window.west + window.east) / 2,
            ]
            * 2
        )
        lats = np.array([window.south] * 5 + [window.north] * 5)
        mx, my = to_metres.transform(lons, lats)
        pad = 2 * res
        x_lo, x_hi = float(np.min(mx)) - pad, float(np.max(mx)) + pad
        y_lo, y_hi = float(np.min(my)) - pad, float(np.max(my)) + pad
        col = np.flatnonzero((xs >= x_lo) & (xs <= x_hi))
        row = np.flatnonzero((ys >= y_lo) & (ys <= y_hi))
        if col.size == 0 or row.size == 0:
            msg = "the eligibility grid does not cover the window"
            raise ChartRenderError(msg)
        block = ds["eligible"].isel(
            y=slice(int(row[0]), int(row[-1]) + 1),
            x=slice(int(col[0]), int(col[-1]) + 1),
        )
        values = np.ma.filled(block.to_numpy(), _OUTSIDE).astype(np.uint8)
        left = float(xs[col[0]]) - res / 2
        top = float(ys[row[0]]) + res / 2
        return values, res, left, top, crs


def _target(window: Window, res: float) -> tuple[int, int, float, float]:
    """Columns, rows and the pixel size (degrees) of the image at the source
    resolution, capped at `_MAX_PIXELS` on the longer side."""
    mid = math.radians((window.south + window.north) / 2)
    d_lat = res / _METRES_PER_DEGREE
    d_lon = res / (_METRES_PER_DEGREE * max(math.cos(mid), 0.2))
    columns = math.ceil(window.width / d_lon)
    rows = math.ceil((window.north - window.south) / d_lat)
    longest = max(columns, rows)
    if longest > _MAX_PIXELS:
        scale = longest / _MAX_PIXELS
        d_lon, d_lat = d_lon * scale, d_lat * scale
        columns = math.ceil(window.width / d_lon)
        rows = math.ceil((window.north - window.south) / d_lat)
    return columns, rows, d_lon, d_lat


def _paint(classes: np.ndarray, theme: str, columns: int) -> bytes:
    rows, cols = classes.shape
    image = np.zeros((rows, cols, 4), dtype=np.uint8)
    open_rgb = _rgb(_COLOURS[theme]["open"])
    natura_rgb = _rgb(_COLOURS[theme]["natura"])
    is_open = classes == 1
    image[is_open, :3] = open_rgb
    image[is_open, 3] = round(_OPEN_ALPHA * 255)
    scale = max(columns / _CARD_WIDTH, 1.0)
    period = max(_HATCH_PERIOD * scale, 2.0)
    stroke = max(_HATCH_STROKE * scale, 1.0)
    jj, ii = np.indices((rows, cols))
    hatched = ((ii + jj) % period) < stroke
    natura = (classes == _NATURA) & hatched
    image[natura, :3] = natura_rgb
    image[natura, 3] = round(_NATURA_ALPHA * 255)
    out = io.BytesIO()
    Image.fromarray(image, "RGBA").save(out, format="PNG", optimize=True)
    return out.getvalue()


def availability_image(path: Path, window: Window) -> Raster:
    """The eligibility grid under `window` as two PNG data URLs (light, dark)
    over the exact lon/lat box they fill."""
    values, res, left, top, crs = _block(path, window)
    columns, rows, d_lon, d_lat = _target(window, res)
    east = window.west + columns * d_lon
    south = window.north - rows * d_lat
    lons = window.west + (np.arange(columns) + 0.5) * d_lon
    lats = window.north - (np.arange(rows) + 0.5) * d_lat
    lon_grid, lat_grid = np.meshgrid(lons, lats)
    to_metres = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    mx, my = to_metres.transform(lon_grid.ravel(), lat_grid.ravel())
    col = np.floor((np.asarray(mx) - left) / res).astype(np.int64)
    row = np.floor((top - np.asarray(my)) / res).astype(np.int64)
    inside = (col >= 0) & (col < values.shape[1]) & (row >= 0) & (row < values.shape[0])
    classes = np.full(col.shape, _OUTSIDE, dtype=np.uint8)
    classes[inside] = values[row[inside], col[inside]]
    image = classes.reshape(rows, columns)
    counted = image != _OUTSIDE
    total = int(counted.sum())
    open_share = float((image == 1).sum() / total) if total else 0.0
    natura_share = float((image == _NATURA).sum() / total) if total else 0.0
    light = base64.b64encode(_paint(image, "light", columns)).decode("ascii")
    dark = base64.b64encode(_paint(image, "dark", columns)).decode("ascii")
    return Raster(
        light=f"data:image/png;base64,{light}",
        dark=f"data:image/png;base64,{dark}",
        west=round(window.west, 5),
        south=round(south, 5),
        east=round(east, 5),
        north=round(window.north, 5),
        columns=columns,
        rows=rows,
        open_share=round(open_share, 4),
        natura_share=round(natura_share, 4),
    )
