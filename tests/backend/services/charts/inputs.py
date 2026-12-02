"""Small input-file builders and a render helper for the file-bound chart tests."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import numpy as np
import xarray as xr

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from tests.backend.services.charts.helpers import bound_over

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload


def write_grid(
    path: Path,
    *,
    lon: Any = (0.5, 1.5, 2.5, 3.5),
    lat: Any = (10.5, 11.5, 12.5),
    times: int = 2,
    variable: str = "wind",
    attrs: dict[str, str] | None = None,
    xname: str = "lon",
    yname: str = "lat",
) -> Path:
    """A `(time, lat, lon)` file whose value is `100 * time + 10 * j + i`."""
    lon_a, lat_a = np.asarray(lon, float), np.asarray(lat, float)
    t, j, i = np.meshgrid(
        np.arange(times), np.arange(len(lat_a)), np.arange(len(lon_a)), indexing="ij"
    )
    data = (100 * t + 10 * j + i).astype(float)
    ds = xr.Dataset(
        {variable: ((("time", yname, xname)), data, attrs or {})},
        coords={
            "time": np.arange(times) + 2000,
            yname: lat_a,
            xname: lon_a,
        },
    )
    ds.to_netcdf(path)
    return path


def write_geojson(path: Path, features: list[tuple[str, list[list[float]]]]) -> Path:
    """Square-ish polygons: `(name, ring)` pairs with a `name` property."""
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": name},
                        "geometry": {"type": "Polygon", "coordinates": [ring]},
                    }
                    for name, ring in features
                ],
            }
        )
    )
    return path


def square(west: float, south: float, east: float, north: float) -> list[list[float]]:
    return [
        [west, south],
        [east, south],
        [east, north],
        [west, north],
        [west, south],
    ]


def render_file_chart(
    source: str,
    query: dict[str, Any],
    files: dict[str, Path],
    form: str | None = None,
    bound: int = 1,
    facet: str | None = None,
) -> ChartPayload:
    """Validate a definition binding the first `bound` of `files` and render it;
    the rest (a window file) resolve alongside."""
    raw: dict[str, Any] = {
        "source": source,
        "query": query,
        "files": list(files)[:bound],
    }
    if form is not None:
        raw["form"] = form
    if facet is not None:
        raw["facet"] = facet
    definition = parse_definition(raw)
    return render_definition(definition, bound_over("files", dict(files)))
