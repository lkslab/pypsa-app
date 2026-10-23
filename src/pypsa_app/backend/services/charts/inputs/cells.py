"""Weather-cell rasters of a run: the capacity factor and the land open to a
technology, one value per 0.3° cutout cell inside a window.

`capacity_factor_{tech}.nc` is the per-cell grid build_renewable_profiles
averages into bus profiles; `availability_matrix_{tech}.nc` the share of each
cell left after the exclusions, per bus. Summed over the buses the matrix says
how open a cell is; a cell with no open land fades on the capacity-factor map
and reads as excluded on the availability one. Cells are kept only where
their centre lies in the run's regions, so a raster is clipped to the run's
land (or sea) without a client-side clip. Band edges follow the artifact's
rule: five equal steps over the spread of the drawn cells, at a round step.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely
import xarray as xr

from pypsa_app.backend.services.charts.inputs.files import techs_of
from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window
    from pypsa_app.backend.services.charts.inputs.files import LayerFiles

__all__ = [
    "CellGrid",
    "availability_cells",
    "bands",
    "capacity_cells",
    "open_share",
    "plain_cells",
    "quantile_bands",
]

_BANDS = 5
_SPREAD = (2.0, 98.0)
_NICE_STEPS = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0)
_OFFSHORE = ("offwind", "offwind-ac", "offwind-dc", "offwind-float")


@dataclass(frozen=True)
class CellGrid:
    """Cells on one regular lon/lat grid: `size` degrees a side, each item
    `(lon, lat, value, open)` with the cell's centre, its value and the share
    of it open to the technology (0 when none)."""

    size: float
    items: list[tuple[float, float, float, float]]


def _grid(data: xr.DataArray) -> xr.DataArray:
    if set(data.dims) >= {"y", "x"}:
        return data.transpose(..., "y", "x")
    msg = f"a weather-cell file needs y and x dimensions, has {list(data.dims)}"
    raise ChartRenderError(msg)


def _size(data: xr.DataArray) -> float:
    xs = data["x"].to_numpy()
    if len(xs) < 2:  # noqa: PLR2004
        return 0.3
    return round(float(abs(xs[1] - xs[0])), 4)


def _inside(data: xr.DataArray, window: Window, size: float) -> xr.DataArray:
    """The cells whose centre lies within a cell of the window."""
    pad = size
    xs, ys = data["x"], data["y"]
    return data.where(
        (xs >= window.west - pad)
        & (xs <= window.east + pad)
        & (ys >= window.south - pad)
        & (ys <= window.north + pad),
        drop=True,
    )


def open_share(files: LayerFiles, tech: str) -> xr.DataArray | None:
    """The share of each cutout cell open to `tech`, summed over the buses
    and, for `offwind`, over the offshore kinds; None without any matrix."""
    paths = [
        files.extra[f"availability:{t}"]
        for t in techs_of(tech)
        if f"availability:{t}" in files.extra
    ]
    if files.data.name.startswith("availability_matrix_"):
        paths.insert(0, files.data)
    if not paths:
        return None
    total: xr.DataArray | None = None
    for path in paths:
        with NETCDF_LOCK, xr.open_dataarray(path) as raw:
            matrix = _grid(raw)
            share = matrix.sum("bus") if "bus" in matrix.dims else matrix
            share = share.load()
        total = share if total is None else total + share.reindex_like(total).fillna(0)
    assert total is not None  # noqa: S101
    return total.clip(0.0, 1.0)


def _centres_in(regions: Any, lons: np.ndarray, lats: np.ndarray) -> np.ndarray:
    union = shapely.union_all(shapely.make_valid(np.asarray(regions, dtype=object)))
    shapely.prepare(union)
    return np.asarray(shapely.contains_xy(union, lons, lats), dtype=bool)


def capacity_cells(
    files: LayerFiles, tech: str, window: Window, regions: Any
) -> CellGrid:
    """The capacity factor per cell inside `window`, in percent, with the
    cell's open share from the availability matrix; the cells whose centre
    lies in `regions` (the run's onshore or offshore regions) or that hold any
    open land, so the raster stops at the run's edge."""
    with NETCDF_LOCK, xr.open_dataarray(files.data) as raw:
        grid = _grid(raw).load()
    size = _size(grid)
    part = _inside(grid, window, size)
    share = open_share(files, tech)
    xs = part["x"].to_numpy()
    ys = part["y"].to_numpy()
    values = part.to_numpy()
    opens = (
        share.reindex(x=xs, y=ys, method="nearest", tolerance=size / 2)
        .fillna(0.0)
        .to_numpy()
        if share is not None
        else np.zeros_like(values)
    )
    lon_grid, lat_grid = np.meshgrid(xs, ys)
    keep = _centres_in(regions, lon_grid.ravel(), lat_grid.ravel()).reshape(
        lat_grid.shape
    )
    items: list[tuple[float, float, float, float]] = []
    for j in range(len(ys)):
        for i in range(len(xs)):
            value = float(values[j, i])
            if not math.isfinite(value) or not (keep[j, i] or opens[j, i] > 0):
                continue
            items.append(
                (
                    round(float(xs[i]), 3),
                    round(float(ys[j]), 3),
                    round(value * 100, 1),
                    round(float(opens[j, i]), 3),
                )
            )
    if not items:
        msg = "no weather cell of the run lies inside the window"
        raise ChartRenderError(msg)
    return CellGrid(size, items)


def plain_cells(
    path: Path, window: Window, keep: Callable[[Any, Any], Any]
) -> CellGrid:
    """The capacity factor per cell of a precomputed file inside `window`, in
    percent, for the cells whose centre `keep(lons, lats)` accepts; every cell
    counts as open, since the store's file knows no exclusions."""
    with NETCDF_LOCK, xr.open_dataarray(path) as raw:
        grid = _grid(raw).load()
    size = _size(grid)
    part = _inside(grid, window, size)
    xs = part["x"].to_numpy()
    ys = part["y"].to_numpy()
    values = part.to_numpy()
    lon_grid, lat_grid = np.meshgrid(xs, ys)
    kept = np.asarray(keep(lon_grid.ravel(), lat_grid.ravel())).reshape(lat_grid.shape)
    items: list[tuple[float, float, float, float]] = []
    for j in range(len(ys)):
        for i in range(len(xs)):
            value = float(values[j, i])
            if not math.isfinite(value) or not kept[j, i]:
                continue
            items.append(
                (
                    round(float(xs[i]), 3),
                    round(float(ys[j]), 3),
                    round(value * 100, 1),
                    1.0,
                )
            )
    if not items:
        msg = "no weather cell of the focus lies inside the window"
        raise ChartRenderError(msg)
    return CellGrid(size, items)


def availability_cells(
    files: LayerFiles, tech: str, window: Window, regions: Any
) -> CellGrid:
    """The share of each cell open to `tech`, in percent, for the cells whose
    centre lies in `regions` (the run's onshore or offshore regions)."""
    share = open_share(files, tech)
    if share is None:
        msg = "the run has no availability matrix for this technology"
        raise ChartRenderError(msg)
    size = _size(share)
    part = _inside(share, window, size)
    xs = part["x"].to_numpy()
    ys = part["y"].to_numpy()
    lon_grid, lat_grid = np.meshgrid(xs, ys)
    keep = _centres_in(regions, lon_grid.ravel(), lat_grid.ravel()).reshape(
        lat_grid.shape
    )
    values = part.to_numpy()
    items: list[tuple[float, float, float, float]] = []
    for j in range(len(ys)):
        for i in range(len(xs)):
            if not keep[j, i]:
                continue
            value = float(values[j, i])
            if not math.isfinite(value):
                value = 0.0
            items.append(
                (
                    round(float(xs[i]), 3),
                    round(float(ys[j]), 3),
                    round(value * 100, 1),
                    round(value, 3),
                )
            )
    if not items:
        msg = "no weather cell of the run's regions lies inside the window"
        raise ChartRenderError(msg)
    return CellGrid(size, items)


def offshore(tech: str) -> bool:
    """Whether `tech` is drawn on the sea (the offshore regions)."""
    return tech in _OFFSHORE


def _nice(step: float) -> float:
    """The round step nearest to `step` (in ratio): 1, 2, 3, 4, 5, 6 or 8
    times a power of ten."""
    if step <= 0:
        return 1.0
    power = 10.0 ** math.floor(math.log10(step))
    candidates = [unit * power for unit in _NICE_STEPS] + [10 * power]
    return float(min(candidates, key=lambda c: abs(math.log(c / step))))


def bands(values: list[float], n: int = _BANDS) -> list[float]:
    """The `n - 1` inner edges of `n` equal bands over the spread of `values`
    (their 2nd to 98th percentile), at a round step: the artifact's rule."""
    if not values:
        return [float(i) for i in range(1, n)]
    low, high = (float(v) for v in np.percentile(values, _SPREAD))
    step = _nice((high - low) / n)
    start = math.floor(low / step) * step + step
    edges = [round(start + i * step, 6) for i in range(n - 1)]
    if edges[-1] <= low or edges[0] >= high:
        # a flat field: bands around its one value
        centre = round((low + high) / 2, 6)
        return [round(centre + (i - (n - 1) / 2 + 0.5) * step, 6) for i in range(n - 1)]
    return edges


def _round_to(value: float, digits: int = 2) -> float:
    """`value` to `digits` significant digits."""
    if value == 0:
        return 0.0
    return round(value, digits - 1 - math.floor(math.log10(abs(value))))


def quantile_bands(values: list[float], n: int = _BANDS) -> list[float]:
    """The `n - 1` inner edges of `n` bands holding about as many values each,
    at two significant digits: for values spread over orders of magnitude,
    where equal steps would put most of them in the first band. Falls back to
    equal bands when the rounded edges collide."""
    if len(values) < n:
        return bands(values, n)
    edges = [
        _round_to(float(v))
        for v in np.percentile(values, [100 * i / n for i in range(1, n)])
    ]
    if any(b <= a for a, b in pairwise(edges)):
        return bands(values, n)
    return edges
