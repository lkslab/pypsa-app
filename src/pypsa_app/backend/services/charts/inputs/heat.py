"""District heating areas and the rock temperature at depth, from the app's
dataset store.

`dh_areas.geojson` holds the Fraunhofer ISI district heating areas the fork
reads (`dh_areas`), simplified to 100 m, each with its heat demand (GWh a
year), area and demand per km²; `district_heat_share.csv` is the fork's own
share of residential heat met by district heating per country.
`geothermal_temperature.nc` is the 3-D temperature model of Limberger et al.
(2014), regridded from 10 km Web Mercator columns to 0.1° cells at 2, 3 and
5 km below ground.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import pandas as pd
import xarray as xr

from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.inputs.shapes import fit, read_shapes
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = [
    "DhArea",
    "DhSurvey",
    "TemperatureGrid",
    "dh_survey",
    "heat_shares",
    "min_gwh",
    "temperature_grid",
]

# Coarser cells beyond this window width (degrees): a continent of 0.1°
# cells is a quarter of a million items.
_FINE_WIDTH: Final = 12.0
_COARSEN: Final = 3
# Per context zoom, the least heat demand an area is drawn with (GWh a year):
# a continent of 8,000 areas weighs 4.5 MB, its areas over 100 GWh hold 76%
# of the demand.
_MIN_GWH: Final[dict[int, float]] = {5: 100.0, 7: 10.0, 9: 0.0}


def min_gwh(zoom: int) -> float:
    """The least heat demand an area is drawn with at `zoom`."""
    return _MIN_GWH[max((z for z in _MIN_GWH if z <= zoom), default=min(_MIN_GWH))]


@dataclass(frozen=True)
class DhArea:
    area_id: int
    country: str
    demand_gwh: float
    area_km2: float
    density: float
    geometry: Any


@dataclass(frozen=True)
class DhSurvey:
    """The areas drawn, what the window's countries hold in all, and which of
    them hold none."""

    areas: list[DhArea]
    demand_gwh: dict[str, float]
    """Heat demand of the areas per country (all of them, drawn or not)."""
    count: dict[str, int]
    without: list[str]
    """The focus countries with no district heating area."""
    small: tuple[int, float] = (0, 0.0)
    """The areas under the zoom's floor, not drawn: how many, GWh."""


def heat_shares(path: Path | None) -> dict[str, float]:
    """The fork's share of residential heat met by district heating, in
    percent, per country."""
    if path is None or not path.is_file():
        return {}
    table = pd.read_csv(path)
    column = next((c for c in table.columns if "share" in c.lower()), None)
    if column is None or "country" not in table.columns:
        return {}
    shares = pd.to_numeric(table[column], errors="coerce")
    return {
        str(c): float(v)
        for c, v in zip(table["country"], shares, strict=True)
        if pd.notna(v)
    }


def dh_survey(
    path: Path,
    window: Window,
    countries: Collection[str] | None,
    floor_gwh: float = 0.0,
) -> DhSurvey:
    """The district heating areas inside `window`, of `countries` when given,
    counted in full but drawn from `floor_gwh` of heat demand up."""
    frame = read_shapes(path)
    missing = {"area_id", "country", "demand_gwh", "area_km2", "density"} - set(
        frame.columns
    )
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(sorted(missing))}"
        raise ChartRenderError(msg)
    without: list[str] = []
    if countries is not None:
        held = set(frame["country"])
        without = [c for c in countries if c not in held]
        frame = frame[frame["country"].isin(countries)]
    fitted, _ = fit(frame.geometry.to_numpy(), window)
    frame = frame.assign(geometry=fitted).dropna(subset=["geometry"])
    if frame.empty:
        msg = "no district heating area lies inside the window"
        raise ChartRenderError(msg)
    by_country = frame.groupby("country")["demand_gwh"]
    demand = {str(c): float(v) for c, v in by_country.sum().items()}
    count = {str(c): int(v) for c, v in by_country.count().items()}
    under = frame["demand_gwh"] < floor_gwh
    small = (int(under.sum()), float(frame.loc[under, "demand_gwh"].sum()))
    frame = frame[~under]
    if frame.empty:
        msg = (
            f"no district heating area of {floor_gwh:g} GWh or more lies inside "
            "the window"
        )
        raise ChartRenderError(msg)
    areas = [
        DhArea(
            int(row.area_id),
            str(row.country),
            float(row.demand_gwh),
            float(row.area_km2),
            float(row.density),
            row.geometry,
        )
        for row in frame.itertuples(index=False)
    ]
    return DhSurvey(areas, demand, count, without, small)


@dataclass(frozen=True)
class TemperatureGrid:
    """The cells drawn at one depth: `size` degrees a side, each item
    `(lon, lat, °C)`."""

    depth_km: int
    size: float
    items: list[tuple[float, float, float]]


def temperature_grid(
    path: Path,
    depth_km: int,
    window: Window,
    keep: Callable[[Any, Any], Any],
) -> TemperatureGrid:
    """The rock temperature at `depth_km` per cell inside `window`, for the
    cells whose centre `keep(lons, lats)` accepts; block means of three by
    three cells on a wide window."""
    with NETCDF_LOCK, xr.open_dataset(path) as raw:
        if "temperature" not in raw:
            msg = f"{path.name} holds no temperature"
            raise ChartRenderError(msg)
        field = raw["temperature"]
        if "depth_km" not in field.dims or depth_km not in field["depth_km"]:
            depths = [int(d) for d in field["depth_km"].to_numpy()]
            msg = f"the temperature model is stored at {depths} km, not {depth_km}"
            raise ChartRenderError(msg)
        names = {k: v for k, v in (("lat", "y"), ("lon", "x")) if k in field.dims}
        layer = field.sel(depth_km=depth_km).rename(names).load()
    layer = layer.sortby("y").sortby("x")
    xs = layer["x"].to_numpy()
    size = round(float(abs(xs[1] - xs[0])), 4) if len(xs) > 1 else 0.1
    pad = size * _COARSEN
    layer = layer.sel(
        x=slice(window.west - pad, window.east + pad),
        y=slice(window.south - pad, window.north + pad),
    )
    if window.east - window.west > _FINE_WIDTH:
        layer = layer.coarsen(x=_COARSEN, y=_COARSEN, boundary="trim").mean()
        size = round(size * _COARSEN, 4)
    xs, ys = layer["x"].to_numpy(), layer["y"].to_numpy()
    if not len(xs) or not len(ys):
        msg = "the temperature model does not reach the window"
        raise ChartRenderError(msg)
    lon_grid, lat_grid = np.meshgrid(xs, ys)
    kept = np.asarray(keep(lon_grid.ravel(), lat_grid.ravel())).reshape(lat_grid.shape)
    values = layer.to_numpy()
    usable = kept & np.isfinite(values)
    items = [
        (round(float(xs[i]), 3), round(float(ys[j]), 3), round(float(values[j, i]), 1))
        for j, i in zip(*np.nonzero(usable), strict=True)
    ]
    if not items:
        msg = "the temperature model has no cell on the focus land"
        raise ChartRenderError(msg)
    return TemperatureGrid(depth_km, size, items)
