"""describe_input over the committed gallery input files."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import (
    CsvDescription,
    FileDescription,
    NetcdfDescription,
    VectorDescription,
)
from pypsa_app.backend.services.charts.inputs import describe

INPUTS = Path(__file__).parent / "gallery_inputs"


def _describe(path: str) -> FileDescription:
    return describe.describe_path(INPUTS / path)


def test_netcdf() -> None:
    d = _describe("cells.nc")

    assert isinstance(d, NetcdfDescription)
    assert d.kind == "netcdf"
    (var,) = d.variables
    assert var.name == "wind"
    assert var.dims == ["time", "lat", "lon"]
    assert var.shape == [2, 6, 6]
    assert (var.long_name, var.units) == ("Wind capacity factor", "1")
    assert d.coords["lon"].size == 6
    assert (d.coords["lon"].min, d.coords["lon"].max) == (6.5, 11.5)
    assert d.attrs["title"] == "Synthetic wind capacity factors"


def test_attribute_strings_are_cut() -> None:
    assert len(describe.cut("x" * 500)) == 200


def test_vector() -> None:
    d = _describe("regions.geojson")

    assert isinstance(d, VectorDescription)
    assert d.kind == "geojson"
    assert d.geometry_types == ["Polygon"]
    assert d.features == 3
    assert d.properties == ["region", "name"]
    assert d.bbox == (6.0, 47.0, 12.0, 53.0)
    assert d.crs == "EPSG:4326"


def test_an_empty_vector_file_has_no_bbox(tmp_path: Path) -> None:
    empty = tmp_path / "empty.geojson"
    empty.write_text('{"type": "FeatureCollection", "features": []}')

    d = describe.describe_path(empty)

    assert isinstance(d, VectorDescription)
    assert (d.features, d.bbox) == (0, None)


def test_csv() -> None:
    d = _describe("plants.csv")

    assert isinstance(d, CsvDescription)
    assert d.kind == "csv"
    assert d.rows == 8
    assert [(c.name, c.dtype) for c in d.columns][:2] == [
        ("name", "str"),
        ("lon", "float"),
    ]
    assert len(d.sample) == 5
    assert d.sample[0]["name"] == "Alder"


def test_the_union_is_discriminated_on_kind() -> None:
    parsed = TypeAdapter(FileDescription).validate_python(
        {"kind": "csv", "columns": [], "rows": 0, "sample": []}
    )
    assert isinstance(parsed, CsvDescription)


def test_an_unsupported_suffix_is_a_422() -> None:
    with pytest.raises(UnprocessableError, match="NetCDF, GeoJSON or CSV"):
        _describe("notes.txt")
    with pytest.raises(UnprocessableError, match="NetCDF, GeoJSON or CSV"):
        asyncio.run(
            describe.describe_input(cast("Any", None), cast("Any", None), "a.txt")
        )
