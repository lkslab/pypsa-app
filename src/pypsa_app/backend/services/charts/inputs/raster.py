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
from typing import TYPE_CHECKING, Any

import numpy as np
import xarray as xr
from PIL import Image
from pyproj import Transformer

from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window
    from pypsa_app.backend.services.datasets.versions import LandRule

__all__ = [
    "ClassRole",
    "Classified",
    "LandShares",
    "Raster",
    "RuledLand",
    "availability_image",
    "landcover_image",
    "ruled_land_image",
]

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


def _target(
    window: Window, res: float, max_pixels: int = _MAX_PIXELS
) -> tuple[int, int, float, float]:
    """Columns, rows and the pixel size (degrees) of the image at the source
    resolution, capped at `max_pixels` on the longer side."""
    mid = math.radians((window.south + window.north) / 2)
    d_lat = res / _METRES_PER_DEGREE
    d_lon = res / (_METRES_PER_DEGREE * max(math.cos(mid), 0.2))
    columns = math.ceil(window.width / d_lon)
    rows = math.ceil((window.north - window.south) / d_lat)
    longest = max(columns, rows)
    if longest > max_pixels:
        scale = longest / max_pixels
        d_lon, d_lat = d_lon * scale, d_lat * scale
        columns = math.ceil(window.width / d_lon)
        rows = math.ceil((window.north - window.south) / d_lat)
    return columns, rows, d_lon, d_lat


def _hatch(rows: int, cols: int, columns: int) -> np.ndarray:
    """The 45° stripes of a hatched area, as wide on the card whatever the
    image's pixel count."""
    scale = max(columns / _CARD_WIDTH, 1.0)
    period = max(_HATCH_PERIOD * scale, 2.0)
    stroke = max(_HATCH_STROKE * scale, 1.0)
    jj, ii = np.indices((rows, cols))
    return ((ii + jj) % period) < stroke


def _paint(classes: np.ndarray, theme: str, columns: int) -> bytes:
    rows, cols = classes.shape
    image = np.zeros((rows, cols, 4), dtype=np.uint8)
    open_rgb = _rgb(_COLOURS[theme]["open"])
    natura_rgb = _rgb(_COLOURS[theme]["natura"])
    is_open = classes == 1
    image[is_open, :3] = open_rgb
    image[is_open, 3] = round(_OPEN_ALPHA * 255)
    natura = (classes == _NATURA) & _hatch(rows, cols, columns)
    image[natura, :3] = natura_rgb
    image[natura, 3] = round(_NATURA_ALPHA * 255)
    out = io.BytesIO()
    Image.fromarray(image, "RGBA").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _sample(  # noqa: PLR0913 - the block, its grid, the window and the cap
    values: np.ndarray,
    res: float,
    left: float,
    top: float,
    crs: str,
    window: Window,
    outside: int,
    *,
    max_pixels: int = _MAX_PIXELS,
) -> tuple[np.ndarray, float, float]:
    """The source cells resampled nearest-neighbour onto the window's lon/lat
    grid at the source resolution: the image, and its east and south edges."""
    columns, rows, d_lon, d_lat = _target(window, res, max_pixels)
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
    classes = np.full(col.shape, outside, dtype=values.dtype)
    classes[inside] = values[row[inside], col[inside]]
    return classes.reshape(rows, columns), east, south


def availability_image(path: Path, window: Window) -> Raster:
    """The eligibility grid under `window` as two PNG data URLs (light, dark)
    over the exact lon/lat box they fill."""
    values, res, left, top, crs = _block(path, window)
    image, east, south = _sample(values, res, left, top, crs, window, _OUTSIDE)
    rows, columns = image.shape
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


@dataclass(frozen=True)
class ClassRole:
    """Land-cover classes painted in one map role, its colours per theme."""

    role: str
    label: str
    codes: frozenset[int]
    light: str
    dark: str
    alpha: float = 0.85


@dataclass(frozen=True)
class Classified:
    """A land-cover image and each role's share of the classified land in it."""

    raster: Raster
    shares: dict[str, float]


# A land-cover block read for a window never exceeds this on its longer side:
# a continent at 250 m would otherwise be half a gigabyte of cells.
_MAX_BLOCK = 4096


def _tif_block(
    path: Path, window: Window
) -> tuple[np.ndarray, float, float, float, str, int]:
    """The GeoTIFF's cells under the window, decimated to at most
    `_MAX_BLOCK` a side: the array, its resolution, its left and top edges in
    the file's CRS, the CRS and its nodata value."""
    import rasterio  # noqa: PLC0415 - GDAL loads only for a land-cover map
    from rasterio.enums import Resampling  # noqa: PLC0415
    from rasterio.windows import from_bounds  # noqa: PLC0415

    with NETCDF_LOCK:
        try:
            dataset = rasterio.open(path)
        except rasterio.errors.RasterioIOError as exc:
            msg = f"{path.name} is not a readable GeoTIFF: {exc}"
            raise ChartRenderError(msg) from exc
        with dataset:
            # CORINE's GeoTIFF names ETRS89-LAEA only in a local CS pyproj
            # cannot read; pypsa-eur reads it as EPSG:3035 too.
            epsg = dataset.crs.to_epsg() if dataset.crs else None
            crs = f"EPSG:{epsg}" if epsg else "EPSG:3035"
            to_file = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
            lons = np.array([window.west, window.east, window.west, window.east] * 2)
            lats = np.array([window.south] * 4 + [window.north] * 4)
            mx, my = to_file.transform(lons, lats)
            bounds = dataset.bounds
            x_lo = max(float(np.min(mx)), bounds.left)
            x_hi = min(float(np.max(mx)), bounds.right)
            y_lo = max(float(np.min(my)), bounds.bottom)
            y_hi = min(float(np.max(my)), bounds.top)
            if x_lo >= x_hi or y_lo >= y_hi:
                msg = f"{path.name} does not cover the window"
                raise ChartRenderError(msg)
            block = from_bounds(x_lo, y_lo, x_hi, y_hi, dataset.transform)
            block = block.round_offsets().round_lengths()
            height = max(int(block.height), 1)
            width = max(int(block.width), 1)
            scale = max(height, width) / _MAX_BLOCK
            out = (
                (max(round(height / scale), 1), max(round(width / scale), 1))
                if scale > 1
                else (height, width)
            )
            values = dataset.read(
                1, window=block, out_shape=out, resampling=Resampling.nearest
            )
            res_x = abs(dataset.transform.a) * width / out[1]
            left, top = dataset.transform * (block.col_off, block.row_off)
            nodata = int(dataset.nodata) if dataset.nodata is not None else 0
    return values, float(res_x), float(left), float(top), crs, nodata


def _paint_roles(image: np.ndarray, roles: tuple[ClassRole, ...], theme: str) -> bytes:
    rows, cols = image.shape
    out = np.zeros((rows, cols, 4), dtype=np.uint8)
    for role in roles:
        mask = np.isin(image, list(role.codes))
        out[mask, :3] = _rgb(role.light if theme == "light" else role.dark)
        out[mask, 3] = round(role.alpha * 255)
    buffer = io.BytesIO()
    Image.fromarray(out, "RGBA").save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def landcover_image(
    path: Path,
    window: Window,
    roles: tuple[ClassRole, ...],
    keep: Callable[[Any, Any], Any] | None = None,
) -> Classified:
    """A land-cover GeoTIFF under `window`, its classes painted by `roles` and
    every other class left transparent, as two PNG data URLs over the exact
    lon/lat box they fill; a pixel whose centre `keep(lons, lats)` refuses
    counts as outside (the map's focus countries)."""
    values, res, left, top, crs, nodata = _tif_block(path, window)
    image, east, south = _sample(values, res, left, top, crs, window, nodata)
    rows, columns = image.shape
    if keep is not None:
        d_lon = (east - window.west) / columns
        d_lat = (window.north - south) / rows
        lons = window.west + (np.arange(columns) + 0.5) * d_lon
        lats = window.north - (np.arange(rows) + 0.5) * d_lat
        lon_grid, lat_grid = np.meshgrid(lons, lats)
        kept = np.asarray(keep(lon_grid.ravel(), lat_grid.ravel())).reshape(
            rows, columns
        )
        image = np.where(kept, image, nodata).astype(image.dtype)
    counted = int((image != nodata).sum())
    shares = {
        role.role: (
            round(float(np.isin(image, list(role.codes)).sum() / counted), 4)
            if counted
            else 0.0
        )
        for role in roles
    }
    light = base64.b64encode(_paint_roles(image, roles, "light")).decode("ascii")
    dark = base64.b64encode(_paint_roles(image, roles, "dark")).decode("ascii")
    raster = Raster(
        light=f"data:image/png;base64,{light}",
        dark=f"data:image/png;base64,{dark}",
        west=round(window.west, 5),
        south=round(south, 5),
        east=round(east, 5),
        north=round(window.north, 5),
        columns=columns,
        rows=rows,
        open_share=0.0,
        natura_share=0.0,
    )
    return Classified(raster, shares)


# CORINE's sea and ocean: no land, left to the map's own sea.
_SEA = 44
# A ruled-land pixel's status.
_RULED_OPEN, _RULED_RING, _RULED_EXCLUDED = 0, 1, 2
# An excluded or ringed class keeps a trace of its colour under the stripes.
_FADED_ALPHA = 0.3
_STRIPE_ALPHA = 0.65
_RING_ALPHA = 0.75
# Nine colours and two stripe patterns compress poorly: a smaller image keeps
# the two themes' PNGs near a megabyte at country and continent scale.
_RULED_MAX_PIXELS = 1400


@dataclass(frozen=True)
class LandShares:
    """How a technology's land rule splits the land in view: each role's
    share, and the shares excluded by class, in the distance ring, and open."""

    roles: dict[str, float]
    excluded: float
    ring: float
    open: float


@dataclass(frozen=True)
class RuledLand:
    """The land cover with a technology's rule over it: the image, its
    shares, and whether the distance ring is drawn (it is not when it is
    narrower than the image's cells)."""

    raster: Raster
    shares: LandShares
    ring_drawn: bool


def _ring_steps(rule: LandRule, res: float) -> int:
    """The dilation steps of the distance ring at `res` metres per cell: the
    fork's excluder dilates `int(distance / res) + 1` times at its own
    resolution with scipy's cross (a diamond), so the ring's reach in metres
    is matched here; 0 when it is narrower than one cell."""
    if rule.distance <= 0 or not rule.distance_codes:
        return 0
    reach = (int(rule.distance / rule.excluder_res) + 1) * rule.excluder_res
    return round(reach / res)


def _ruled_status(
    codes: np.ndarray, nodata: int, rule: LandRule, steps: int
) -> np.ndarray:
    land = (codes != nodata) & (codes != _SEA)
    excluded = land & ~np.isin(codes, list(rule.allowed))
    status = np.full(codes.shape, _RULED_OPEN, dtype=np.uint8)
    if steps:
        from scipy.ndimage import binary_dilation  # noqa: PLC0415

        near = binary_dilation(
            np.isin(codes, list(rule.distance_codes)), iterations=steps
        )
        status[near & land] = _RULED_RING
    status[excluded] = _RULED_EXCLUDED
    return status


def _paint_ruled(
    image: np.ndarray,
    status: np.ndarray,
    roles: tuple[ClassRole, ...],
    theme: str,
    columns: int,
    inks: dict[str, str],
) -> bytes:
    rows, cols = image.shape
    out = np.zeros((rows, cols, 4), dtype=np.uint8)
    stripes = _hatch(rows, cols, columns)
    open_ = status == _RULED_OPEN
    for role in roles:
        mask = np.isin(image, list(role.codes))
        out[mask, :3] = _rgb(role.light if theme == "light" else role.dark)
        out[mask, 3] = np.where(
            open_[mask], round(role.alpha * 255), round(_FADED_ALPHA * 255)
        )
    painted = out[:, :, 3] > 0
    # a class the rule leaves out: its faded colour under stripes
    striped = painted & (status == _RULED_EXCLUDED) & stripes
    out[striped, :3] = _rgb(inks["excluded"])
    out[striped, 3] = round(_STRIPE_ALPHA * 255)
    # the ring: one flat grey wash, so it never reads as the striped classes
    ring = painted & (status == _RULED_RING)
    out[ring, :3] = _rgb(inks["ring"])
    out[ring, 3] = round(_RING_ALPHA * 255)
    buffer = io.BytesIO()
    Image.fromarray(out, "RGBA").save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def ruled_land_image(
    path: Path,
    window: Window,
    roles: tuple[ClassRole, ...],
    rule: LandRule,
    inks: dict[str, dict[str, str]],
    keep: Callable[[Any, Any], Any] | None = None,
) -> RuledLand:
    """A land-cover GeoTIFF under `window`, its classes painted by `roles`,
    the classes `rule` does not allow faded and striped in the `excluded`
    ink, and the land within the rule's distance of its `distance_codes`
    washed flat in the `ring` ink (`inks[theme]`); sea and nodata
    transparent.
    The ring is drawn on the file's own grid, read past the window by its
    reach so a town just outside still rings the land inside."""
    pad_m = rule.distance + rule.excluder_res if rule.distance > 0 else 0.0
    mid = math.radians((window.south + window.north) / 2)
    pad_lat = pad_m / _METRES_PER_DEGREE
    pad_lon = pad_m / (_METRES_PER_DEGREE * max(math.cos(mid), 0.2))
    read = type(window)(
        window.west - pad_lon,
        window.south - pad_lat,
        window.east + pad_lon,
        window.north + pad_lat,
    )
    values, res, left, top, crs, nodata = _tif_block(path, read)
    steps = _ring_steps(rule, res)
    status_block = _ruled_status(values, nodata, rule, steps)
    image, east, south = _sample(
        values, res, left, top, crs, window, nodata, max_pixels=_RULED_MAX_PIXELS
    )
    status, _, _ = _sample(
        status_block,
        res,
        left,
        top,
        crs,
        window,
        _RULED_OPEN,
        max_pixels=_RULED_MAX_PIXELS,
    )
    rows, columns = image.shape
    land = (image != nodata) & (image != _SEA)
    if keep is not None:
        d_lon = (east - window.west) / columns
        d_lat = (window.north - south) / rows
        lons = window.west + (np.arange(columns) + 0.5) * d_lon
        lats = window.north - (np.arange(rows) + 0.5) * d_lat
        lon_grid, lat_grid = np.meshgrid(lons, lats)
        kept = np.asarray(keep(lon_grid.ravel(), lat_grid.ravel())).reshape(
            rows, columns
        )
        land &= kept
        image = np.where(kept, image, nodata).astype(image.dtype)
    counted = int(land.sum())

    def share(mask: np.ndarray) -> float:
        return round(float((mask & land).sum() / counted), 4) if counted else 0.0

    shares = LandShares(
        roles={role.role: share(np.isin(image, list(role.codes))) for role in roles},
        excluded=share(status == _RULED_EXCLUDED),
        ring=share(status == _RULED_RING),
        open=share(status == _RULED_OPEN),
    )
    light, dark = (
        base64.b64encode(
            _paint_ruled(image, status, roles, theme, columns, inks[theme])
        ).decode("ascii")
        for theme in ("light", "dark")
    )
    raster = Raster(
        light=f"data:image/png;base64,{light}",
        dark=f"data:image/png;base64,{dark}",
        west=round(window.west, 5),
        south=round(south, 5),
        east=round(east, 5),
        north=round(window.north, 5),
        columns=columns,
        rows=rows,
        open_share=shares.open,
        natura_share=0.0,
    )
    return RuledLand(raster, shares, steps > 0)
