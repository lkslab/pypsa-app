"""What an input file holds, read cheaply so a chart can be drawn from it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from rasterio.enums import Resampling
from rasterio.warp import transform_bounds

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import (
    CoordRange,
    CsvColumn,
    CsvDescription,
    FileDescription,
    NetcdfDescription,
    NetcdfVariable,
    RasterDescription,
    RasterValue,
    VectorDescription,
)
from pypsa_app.backend.services.charts.inputs.kinds import (
    CSV,
    NETCDF,
    RASTER,
    VECTOR,
)
from pypsa_app.backend.services.charts.inputs.readers import (
    open_dataset,
    open_raster,
    raster_crs,
    read_frame,
    read_vector,
)
from pypsa_app.backend.services.charts.inputs.resolve import resolve_inputs

if TYPE_CHECKING:
    import rasterio
    import xarray as xr
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

__all__ = ["cut", "describe_input", "describe_path"]

ATTR_LIMIT = 200
SAMPLE_ROWS = 5
RASTER_VALUES = 64
RASTER_SAMPLE_PIXELS = 1_000_000
_SUFFIXES = NETCDF | RASTER | VECTOR | CSV
_UNSUPPORTED = "{!r} is not a NetCDF, GeoTIFF, GeoJSON or CSV file"
_DTYPES = {"i": "int", "u": "int", "f": "float", "b": "bool", "M": "datetime"}


def cut(value: object) -> str:
    """`value` as a string of at most `ATTR_LIMIT` characters."""
    return str(value)[:ATTR_LIMIT]


def _extent(values: Any) -> tuple[float | str | None, float | str | None]:
    if values.size == 0:
        return None, None
    if np.issubdtype(values.dtype, np.number):
        return float(values.min()), float(values.max())
    flat = values.astype(str)
    return str(flat.min()), str(flat.max())


def _label(var: xr.DataArray, key: str) -> str | None:
    value = var.attrs.get(key)
    return None if value is None else cut(value)


def _netcdf(local: Path) -> NetcdfDescription:
    with open_dataset(local) as ds:
        return NetcdfDescription(
            variables=[
                NetcdfVariable(
                    name=str(name),
                    dims=[str(d) for d in var.dims],
                    shape=[int(n) for n in var.shape],
                    long_name=_label(var, "long_name"),
                    units=_label(var, "units"),
                )
                for name, var in ds.data_vars.items()
            ],
            coords={
                str(name): CoordRange(size=int(coord.size), min=lo, max=hi)
                for name, coord in ds.coords.items()
                for lo, hi in [_extent(coord.values)]
            },
            attrs={str(k): cut(v) for k, v in ds.attrs.items()},
        )


def _raster_values(src: rasterio.DatasetReader) -> tuple[list[RasterValue], bool]:
    """The most frequent values of band 1 from a read of about 1M pixels."""
    scale = max(1.0, (src.width * src.height / RASTER_SAMPLE_PIXELS) ** 0.5)
    shape = (max(1, int(src.height / scale)), max(1, int(src.width / scale)))
    band = src.read(1, out_shape=shape, masked=True, resampling=Resampling.nearest)
    found, counts = np.unique(band.compressed(), return_counts=True)
    order = np.argsort(-counts, kind="stable")
    values = [RasterValue(value=float(found[i]), count=int(counts[i])) for i in order]
    return values[:RASTER_VALUES], len(values) > RASTER_VALUES


def _raster(local: Path) -> RasterDescription:
    with open_raster(local) as src:
        crs = raster_crs(src)
        left, bottom, right, top = src.bounds
        integer = np.issubdtype(np.dtype(src.dtypes[0]), np.integer)
        values, truncated = _raster_values(src) if integer else (None, False)
        return RasterDescription(
            bands=src.count,
            dtype=src.dtypes[0],
            crs=crs.to_string(),
            width=src.width,
            height=src.height,
            pixel_size=(abs(src.transform.a), abs(src.transform.e)),
            bounds=(left, bottom, right, top),
            bbox=transform_bounds(crs, "EPSG:4326", left, bottom, right, top),
            nodata=src.nodata,
            values=values,
            values_truncated=truncated,
        )


def _vector(local: Path) -> VectorDescription:
    features = read_vector(local)
    bbox = None
    if len(features):
        west, south, east, north = (float(b) for b in features.total_bounds)
        bbox = (west, south, east, north)
    return VectorDescription(
        geometry_types=sorted({str(g) for g in features.geom_type.dropna()}),
        features=len(features),
        properties=[str(c) for c in features.columns if c != features.geometry.name],
        bbox=bbox,
        crs=features.crs.to_string(),
    )


def _csv(local: Path) -> CsvDescription:
    frame = read_frame(local)
    sample = json.loads(frame.head(SAMPLE_ROWS).to_json(orient="records"))
    return CsvDescription(
        columns=[
            CsvColumn(name=str(name), dtype=_DTYPES.get(dtype.kind, "str"))
            for name, dtype in frame.dtypes.items()
        ],
        rows=len(frame),
        sample=sample,
    )


def describe_path(local: Path, suffix: str | None = None) -> FileDescription:
    """The description of the file at `local`, its kind following the suffix."""
    suffix = (suffix or local.suffix).lower()
    if suffix not in _SUFFIXES:
        raise UnprocessableError(_UNSUPPORTED.format(local.name))
    if suffix in NETCDF:
        return _netcdf(local)
    if suffix in RASTER:
        return _raster(local)
    if suffix in VECTOR:
        return _vector(local)
    return _csv(local)


async def describe_input(db: Session, project: Project, path: str) -> FileDescription:
    """The kind, structure and extent of the project file at `path`.

    The kind follows the suffix. Raises the door's `FileStateError` for a file the
    hub cannot serve.
    """
    suffix = Path(path).suffix.lower()
    if suffix not in _SUFFIXES:
        raise UnprocessableError(_UNSUPPORTED.format(path))
    (resolved,) = await resolve_inputs(db, project, [path])
    return await asyncio.to_thread(describe_path, resolved.local, suffix)
