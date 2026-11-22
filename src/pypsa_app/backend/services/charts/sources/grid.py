"""The `grid` source: a gridded NetCDF variable drawn as cells."""

from __future__ import annotations

import math
import warnings
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import shapely

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import GridData
from pypsa_app.backend.schemas.charts import ChartPayload, GridChart
from pypsa_app.backend.services.charts.inputs.readers import (
    local_path,
    open_dataset,
    reduce_dim,
)
from pypsa_app.backend.services.charts.inputs.window import resolve_window

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import xarray as xr

    from pypsa_app.backend.schemas.chart_inputs import Bbox, GridQuery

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


def _coarsen_factor(nx: int, ny: int) -> int:
    k = 1
    while math.ceil(nx / k) * math.ceil(ny / k) > MAX_GRID_CELLS:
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


class GridSource:
    """A NetCDF variable as a coloured cell grid."""

    name: Final = "grid"

    def render(
        self,
        definition: GridChart,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartPayload:
        """Read, reduce, frame, mask and coarsen the bound variable."""
        query = definition.query
        resolved = dict(zip(network_ids, records, strict=True))
        with open_dataset(local_path(resolved, definition.files[0])) as ds:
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
        factor = _coarsen_factor(len(xs), len(ys))
        if factor > 1:
            grid = _block_mean(grid, factor)
            xs, ys = _blocks(xs, factor), _blocks(ys, factor)
            notes.append(f"coarsened \u00d7{factor} to {MAX_GRID_CELLS} cells")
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


SOURCE = GridSource()
