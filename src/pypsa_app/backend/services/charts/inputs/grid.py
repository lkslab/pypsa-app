"""The `grid` source: a gridded NetCDF variable drawn as cells."""

from __future__ import annotations

import math
import warnings
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import shapely
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform as warp_points
from rasterio.warp import transform_bounds

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import GridCategory, GridData
from pypsa_app.backend.schemas.charts import ChartLint, ChartPayload, GridChart
from pypsa_app.backend.services.charts.inputs.kinds import RASTER
from pypsa_app.backend.services.charts.inputs.readers import (
    local_path,
    open_dataset,
    open_raster,
    raster_crs,
    reduce_dim,
)
from pypsa_app.backend.services.charts.inputs.window import resolve_window
from pypsa_app.backend.services.charts.lint import grid_lint
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import rasterio
    import xarray as xr

    from pypsa_app.backend.schemas.chart_inputs import Bbox, GridClass, GridQuery
    from pypsa_app.backend.services.charts.bind import Bound

MAX_GRID_CELLS = 40_000
_SPACING_TOLERANCE = 0.01
_MAX_LON = 360.0
_MAX_LAT = 90.0
_X_NAMES = ("x", "lon", "longitude")
_Y_NAMES = ("y", "lat", "latitude")


def _dim(dims: Sequence[Any], given: str | None, names: tuple[str, ...]) -> str | None:
    if given is not None:
        return given if given in dims else None
    found = [str(d) for d in dims if str(d) in names]
    return found[0] if found else None


def _variable(ds: xr.Dataset, query: GridQuery) -> tuple[xr.DataArray, str, str, str]:
    """The variable and its x and y dimensions, defaulted where the query omits them."""
    if query.variable is not None:
        name = query.variable
        if name not in ds.data_vars:
            msg = (
                f"unknown variable {name!r}. "
                f"Variables: {', '.join(map(str, ds.data_vars))}"
            )
            raise UnprocessableError(msg)
        da = ds[name]
        x = query.x or _dim(da.dims, None, _X_NAMES)
        y = query.y or _dim(da.dims, None, _Y_NAMES)
        if x is None or y is None:
            msg = (
                f"cannot tell the x and y dimensions of {name!r}. "
                f"Dimensions: {', '.join(map(str, da.dims))}"
            )
            raise UnprocessableError(msg)
        return da, str(name), x, y
    matches = [
        (str(n), x, y)
        for n, v in ds.data_vars.items()
        if (x := _dim(v.dims, query.x, _X_NAMES))
        and (y := _dim(v.dims, query.y, _Y_NAMES))
    ]
    if len(matches) != 1:
        shown = ", ".join(n for n, _, _ in matches) or ", ".join(map(str, ds.data_vars))
        msg = (
            "set `variable`: the file has "
            f"{'no' if not matches else 'several'} variables with x and y "
            f"dimensions. Variables: {shown}"
        )
        raise UnprocessableError(msg)
    name, x, y = matches[0]
    return ds[name], name, x, y


def _reduce(
    da: xr.DataArray, query: GridQuery, x: str, y: str
) -> tuple[xr.DataArray, list[str]]:
    for dim in query.reduce:
        if dim not in da.dims or dim in (x, y):
            msg = (
                f"unknown dimension {dim!r} to reduce. "
                f"Dimensions: {', '.join(map(str, da.dims))}"
            )
            raise UnprocessableError(msg)
    notes: list[str] = []
    for name in [d for d in da.dims if d not in (x, y)]:
        dim = str(name)
        how = query.reduce.get(dim)
        if how is None:
            notes.append(f"{dim}: mean over {da.sizes[dim]}")
            how = "mean"
        da = reduce_dim(da, dim, how)
    return da, notes


def _axis(da: xr.DataArray, dim: str, limit: float, label: str) -> np.ndarray:
    if dim not in da.dims:
        msg = f"unknown dimension {dim!r}. Dimensions: {', '.join(map(str, da.dims))}"
        raise UnprocessableError(msg)
    values = np.asarray(da[dim].to_numpy(), dtype=float)
    if len(values) and np.nanmax(np.abs(values)) > limit:
        msg = (
            f"{label} {dim!r} has values beyond ±{limit:g}: the grid is projected; "
            "reproject it to lon/lat in the sandbox"
        )
        raise UnprocessableError(msg)
    steps = np.abs(np.diff(values))
    if len(steps) and np.max(np.abs(steps - np.median(steps))) > (
        _SPACING_TOLERANCE * np.median(steps)
    ):
        msg = f"{label} {dim!r} has uneven spacing; resample the grid in the sandbox"
        raise UnprocessableError(msg)
    return values


def _step(values: np.ndarray) -> float:
    return float(np.median(np.abs(np.diff(values)))) if len(values) > 1 else 1.0


def _coarsen_factor(nx: int, ny: int, max_cells: int) -> int:
    k = 1
    while math.ceil(nx / k) * math.ceil(ny / k) > max_cells:
        k += 1
    return k


def _block_mean(values: np.ndarray, k: int) -> np.ndarray:
    """Mean of the non-null cells of each k by k block of the last two axes, NaN where
    all are null."""
    ny, nx = values.shape[-2:]
    pad_y, pad_x = -ny % k, -nx % k
    padded = np.pad(
        values,
        [(0, 0)] * (values.ndim - 2) + [(0, pad_y), (0, pad_x)],
        constant_values=np.nan,
    )
    shape = (*values.shape[:-2], (ny + pad_y) // k, k, (nx + pad_x) // k, k)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        means: np.ndarray = np.nanmean(padded.reshape(shape), axis=(-3, -1))
    return means


def _blocks(axis: np.ndarray, k: int) -> np.ndarray:
    """The centre of each run of `k` cells of an axis (the last run may be short)."""
    return np.array([axis[i : i + k].mean() for i in range(0, len(axis), k)])


def _cells(
    xs: np.ndarray,
    ys: np.ndarray,
    grid: np.ndarray,
    bbox: Bbox,
    mask: shapely.Geometry | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    west, south, east, north = bbox
    keep_x = (xs >= west) & (xs <= east)
    keep_y = (ys >= south) & (ys <= north)
    if not keep_x.any() or not keep_y.any():
        msg = "the window holds no grid cells"
        raise UnprocessableError(msg)
    xs, ys = xs[keep_x], ys[keep_y]
    grid = grid[np.ix_(keep_y, keep_x)]
    if mask is not None:
        gx, gy = np.meshgrid(xs, ys)
        grid = np.where(shapely.contains_xy(mask, gx, gy), grid, np.nan)
    return xs, ys, grid


_LONLAT = "EPSG:4326"


def _pixel_degrees(
    src: rasterio.DatasetReader, crs: Any, bbox: Bbox, *, lonlat: bool
) -> tuple[float, float]:
    """The size of one source pixel in degrees, transformed at the window's centre
    unless the file is lon/lat."""
    if lonlat:
        return abs(src.res[0]), abs(src.res[1])
    west, south, east, north = bbox
    lon, lat = (west + east) / 2, (south + north) / 2
    (cx,), (cy,) = warp_points(_LONLAT, crs, [lon], [lat])
    px, py = abs(src.res[0]), abs(src.res[1])
    lons, lats = warp_points(
        crs,
        _LONLAT,
        [cx - px / 2, cx + px / 2, cx, cx],
        [cy, cy, cy - py / 2, cy + py / 2],
    )
    return abs(lons[1] - lons[0]), abs(lats[3] - lats[2])


def _snap(lo: float, hi: float, origin: float, step: float) -> tuple[float, float]:
    """`lo`..`hi` widened outward to the pixel edges `origin + i * step`."""
    return (
        origin + math.floor((lo - origin) / step + 1e-9) * step,
        origin + math.ceil((hi - origin) / step - 1e-9) * step,
    )


def _warp_read(
    src: rasterio.DatasetReader,
    crs: Any,
    band: int,
    extent: Bbox,
    shape: tuple[int, int],
    resampling: Resampling,
    *,
    vote_nodata: bool = False,
) -> np.ndarray:
    """Band `band` warped to lon/lat over `extent` at `shape` (rows, cols), north
    row first, with nodata and pixels beyond the source as NaN. With `vote_nodata`
    the nodata code is an ordinary value in the warp (so a mode can pick it) and is
    nulled afterwards."""
    west, south, east, north = extent
    rows, cols = shape
    transform = Affine(
        (east - west) / cols, 0.0, west, 0.0, -(north - south) / rows, north
    )
    with WarpedVRT(
        src,
        crs=_LONLAT,
        src_crs=crs,
        transform=transform,
        width=cols,
        height=rows,
        resampling=resampling,
        src_nodata=None if vote_nodata else src.nodata,
        add_alpha=True,
    ) as vrt:
        values: np.ndarray = vrt.read(band).astype(float)
        # The alpha band is 0 where the source is nodata or does not reach.
        values[vrt.read(vrt.count) == 0] = np.nan
        if vote_nodata and src.nodata is not None:
            values[values == src.nodata] = np.nan
    return values


def _resampling(
    src: rasterio.DatasetReader, band: int, *, classed: bool, factor: int
) -> Resampling:
    """Mode for coarsened classes, nearest for other integers, average for floats."""
    dtype = src.dtypes[band - 1]
    integer = np.issubdtype(np.dtype(dtype), np.integer)
    if classed and not integer:
        msg = f"`classes` needs an integer band: band {band} is {dtype}"
        raise UnprocessableError(msg)
    if classed and factor > 1:
        return Resampling.mode
    return Resampling.nearest if integer else Resampling.average


def _class_indices(grid: np.ndarray, classes: Sequence[GridClass]) -> np.ndarray:
    """Pixel codes as class indices; unlisted codes and NaN become NaN."""
    out = np.full(grid.shape, np.nan)
    for index, cls in enumerate(classes):
        out[np.isin(grid, cls.codes)] = index
    return out


class GridSource:
    """A NetCDF variable as a coloured cell grid."""

    name: Final = "grid"
    binds: Final = "files"

    def __init__(self, max_cells: int = MAX_GRID_CELLS) -> None:
        self.max_cells = max_cells

    def render(self, definition: GridChart, bound: Bound) -> ChartPayload:
        """Read, reduce, frame, mask and coarsen the bound variable."""
        query = definition.query
        resolved = bound.locals
        path = local_path(resolved, definition.files[0])
        if path.suffix.lower() in RASTER:
            return self._render_raster(definition, path, resolved)
        if query.classes is not None:
            msg = "`classes` applies to GeoTIFF files only; a NetCDF variable has none"
            raise UnprocessableError(msg)
        if query.band is not None:
            msg = "`band` applies to GeoTIFF files only; a NetCDF variable has none"
            raise UnprocessableError(msg)
        with open_dataset(path) as ds:
            da, variable, x, y = _variable(ds, query)
            da, notes = _reduce(da, query, x, y)
            da = da.load()
        xs = _axis(da, x, _MAX_LON, "x")
        ys = _axis(da, y, _MAX_LAT, "y")
        grid = np.asarray(da.transpose(y, x).to_numpy(), dtype=float)
        # Ascending axes, so rows run south to north.
        if len(xs) > 1 and xs[0] > xs[-1]:
            xs, grid = xs[::-1], grid[:, ::-1]
        if len(ys) > 1 and ys[0] > ys[-1]:
            ys, grid = ys[::-1], grid[::-1, :]
        half_x, half_y = _step(xs) / 2, _step(ys) / 2
        extent: Bbox = (
            float(xs[0] - half_x),
            float(ys[0] - half_y),
            float(xs[-1] + half_x),
            float(ys[-1] + half_y),
        )
        frame = resolve_window(query.window, resolved, extent)
        xs, ys, grid = _cells(xs, ys, grid, frame.bbox, frame.mask)
        factor = _coarsen_factor(len(xs), len(ys), self.max_cells)
        if factor > 1:
            grid = _block_mean(grid, factor)
            xs, ys = _blocks(xs, factor), _blocks(ys, factor)
            notes.append(f"coarsened \u00d7{factor} to {self.max_cells} cells")
        title = query.title or str(da.attrs.get("long_name") or variable)
        unit = query.unit or da.attrs.get("units")
        return ChartPayload(
            data=GridData(
                x=xs.tolist(),
                y=ys.tolist(),
                values=[
                    [None if np.isnan(v) else float(v) for v in row] for row in grid
                ],
                name=title,
                factor=factor,
                bbox=frame.bbox,
                context=frame.context,
            ),
            unit=str(unit) if unit else None,
            title=title,
            notes=notes,
        )

    def _render_raster(
        self,
        definition: GridChart,
        path: Path,
        resolved: Mapping[str, Path],
    ) -> ChartPayload:
        """A GeoTIFF band warped to a lon/lat grid over the window."""
        query = definition.query
        band = query.band or 1
        with open_raster(path) as src:
            crs = raster_crs(src)
            if band > src.count:
                msg = (
                    f"unknown band {band}: {path.name} has {src.count} "
                    f"band{'s' if src.count != 1 else ''}"
                )
                raise UnprocessableError(msg)
            lonlat = crs.to_epsg() == 4326  # noqa: PLR2004
            bounds: Bbox = (
                tuple(src.bounds)
                if lonlat
                else tuple(transform_bounds(crs, _LONLAT, *src.bounds))
            )
            frame = resolve_window(query.window, resolved, bounds)
            west = max(frame.bbox[0], bounds[0])
            south = max(frame.bbox[1], bounds[1])
            east = min(frame.bbox[2], bounds[2])
            north = min(frame.bbox[3], bounds[3])
            if west >= east or south >= north:
                msg = "the window holds no grid cells"
                raise UnprocessableError(msg)
            px, py = _pixel_degrees(src, crs, (west, south, east, north), lonlat=lonlat)
            if lonlat:
                # The source grid's pixel edges, so factor 1 returns it untouched.
                west, east = _snap(west, east, src.bounds.left, px)
                north, south = (-v for v in _snap(-north, -south, -src.bounds.top, py))
            cols = max(1, round((east - west) / px))
            rows = max(1, round((north - south) / py))
            factor = _coarsen_factor(cols, rows, self.max_cells)
            cols, rows = math.ceil(cols / factor), math.ceil(rows / factor)
            extent: Bbox = (
                west,
                north - rows * py * factor,
                west + cols * px * factor,
                north,
            )
            classed = query.classes is not None
            resampling = _resampling(src, band, classed=classed, factor=factor)
            grid = _warp_read(
                src,
                crs,
                band,
                extent,
                (rows, cols),
                resampling,
                vote_nodata=classed and factor > 1,
            )
            title = query.title or src.descriptions[band - 1] or path.stem
            unit = query.unit or src.units[band - 1]
        # Block centres from edges clamped to the data, so the padded last
        # block keeps a centre inside the window.
        cw, ch = px * factor, py * factor
        x_lo = extent[0] + np.arange(cols) * cw
        xs = (x_lo + np.minimum(x_lo + cw, east)) / 2
        y_lo = extent[1] + np.arange(rows) * ch
        ys = (np.maximum(y_lo, south) + y_lo + ch) / 2
        grid = grid[::-1]
        xs, ys, grid = _cells(xs, ys, grid, frame.bbox, frame.mask)
        categories = None
        if query.classes is not None:
            grid = _class_indices(grid, query.classes)
            categories = [
                GridCategory(label=c.label, color=c.color) for c in query.classes
            ]
        notes: list[str] = []
        if factor > 1:
            notes.append(f"coarsened \u00d7{factor} to {self.max_cells} cells")
        return ChartPayload(
            data=GridData(
                x=xs.tolist(),
                y=ys.tolist(),
                values=[
                    [None if np.isnan(v) else float(v) for v in row] for row in grid
                ],
                name=title,
                factor=factor,
                bbox=frame.bbox,
                context=frame.context,
                categories=categories,
            ),
            unit=str(unit) if unit else None,
            title=title,
            notes=notes,
        )

    def title(self, definition: GridChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: GridChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return grid_lint(payload)

    def check(self, definition: GridChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = GridSource()
