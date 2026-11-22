"""The geometry source: vector features, optionally joined to a table."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import geopandas as gpd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import GeometryData
from pypsa_app.backend.services.charts.sources.geometry import (
    MAX_VERTICES,
    _cap_points,
)
from tests.backend.services.charts.inputs import (
    render_file_chart,
    square,
    write_geojson,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload


def _data(payload: ChartPayload) -> GeometryData:
    assert isinstance(payload.data, GeometryData)
    return payload.data


def _regions(tmp_path: Path) -> Path:
    return write_geojson(
        tmp_path / "regions.geojson",
        [
            ("A", square(0, 0, 2, 2)),
            ("B", square(2, 0, 4, 2)),
            ("C", square(4, 0, 6, 2)),
        ],
    )


def _geometry(
    query: dict[str, Any],
    files: dict[str, Path],
    form: str | None = None,
    bound: int = 1,
) -> ChartPayload:
    return render_file_chart("geometry", query, files, form, bound)


def test_choropleth_with_value(tmp_path: Path) -> None:
    path = tmp_path / "r.geojson"
    path.write_text(
        '{"type":"FeatureCollection","features":['
        '{"type":"Feature","properties":{"name":"A","pop":3,"extra":1},'
        '"geometry":{"type":"Polygon","coordinates":[[[0,0],[2,0],[2,2],[0,2],[0,0]]]}}]}'
    )
    payload = _geometry({"value": "pop", "unit": "people"}, {"r.geojson": path})
    data = _data(payload)
    assert data.geometry == "polygon"
    assert data.value == "pop"
    assert data.features[0]["properties"] == {"pop": 3, "name": "A"}
    assert data.bbox == (0.0, 0.0, 2.0, 2.0)
    assert len(data.key) == 16
    assert data.simplified is None
    assert payload.title == "pop"
    assert payload.unit == "people"


def test_outline_only_choropleth_has_null_value(tmp_path: Path) -> None:
    payload = _geometry({}, {"regions.geojson": _regions(tmp_path)})
    data = _data(payload)
    assert data.value is None
    assert len(data.features) == 3
    assert payload.title == "regions"


def test_points_from_csv(tmp_path: Path) -> None:
    path = tmp_path / "sites.csv"
    path.write_text("lon,lat,kind,mw\n1.123456789,2,wind,5\n3,4,solar,7\n")
    payload = _geometry(
        {"value": "mw", "category": "kind"}, {"sites.csv": path}, form="points"
    )
    data = _data(payload)
    assert data.geometry == "point"
    assert data.category == "kind"
    first = data.features[0]
    assert first["geometry"]["coordinates"] == [1.12346, 2.0]
    assert first["properties"] == {"mw": 5, "kind": "wind"}


def test_lines_from_wkt(tmp_path: Path) -> None:
    path = tmp_path / "lines.csv"
    path.write_text('id,geom\n1,"LINESTRING (0 0, 1 1)"\n2,"LINESTRING (1 1, 2 0)"\n')
    payload = _geometry({"wkt": "geom"}, {"lines.csv": path}, form="lines")
    data = _data(payload)
    assert data.geometry == "line"
    assert len(data.features) == 2


def test_join_fills_values_and_notes_unmatched(tmp_path: Path) -> None:
    table = tmp_path / "t.csv"
    table.write_text("name,year,v\nA,1,1\nA,2,2\nB,1,10\nB,2,99\n")
    payload = _geometry(
        {
            "join": {
                "file": "t.csv",
                "on": "name",
                "value": "v",
                "filters": {"year": 1},
            }
        },
        {"regions.geojson": _regions(tmp_path), "t.csv": table},
        bound=2,
    )
    data = _data(payload)
    assert data.value == "v"
    values = {f["properties"]["name"]: f["properties"]["v"] for f in data.features}
    assert values == {"A": 1, "B": 10, "C": None}
    assert any("1 feature" in n for n in payload.notes)


def test_join_aggregates_by_key(tmp_path: Path) -> None:
    table = tmp_path / "t.csv"
    table.write_text("region,v\nA,1\nA,2\n")
    data = _data(
        _geometry(
            {"join": {"file": "t.csv", "on": "name", "key": "region", "value": "v"}},
            {"regions.geojson": _regions(tmp_path), "t.csv": table},
            bound=2,
        )
    )
    assert data.features[0]["properties"]["v"] == 3


def test_points_on_polygons_are_refused(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match=r"Polygon.*choropleth"):
        _geometry({}, {"regions.geojson": _regions(tmp_path)}, form="points")


def test_clips_to_file_window(tmp_path: Path) -> None:
    window = write_geojson(tmp_path / "w.geojson", [("W", square(1, 0, 3, 2))])
    data = _data(
        _geometry(
            {"window": {"file": "w.geojson"}},
            {"regions.geojson": _regions(tmp_path), "w.geojson": window},
        )
    )
    assert [f["properties"]["name"] for f in data.features] == ["A", "B"]
    assert data.bbox == (1.0, 0.0, 3.0, 2.0)
    assert data.context is not None
    xs = [c[0] for f in data.features for c in f["geometry"]["coordinates"][0]]
    assert min(xs) == 1.0
    assert max(xs) == 3.0


def test_many_vertices_are_simplified(tmp_path: Path) -> None:
    n = MAX_VERTICES + 50_000
    ring = [
        [10 * math.cos(2 * math.pi * i / n), 10 * math.sin(2 * math.pi * i / n)]
        for i in range(n)
    ]
    ring.append(ring[0])
    path = write_geojson(tmp_path / "big.geojson", [("big", ring)])
    payload = _geometry({}, {"big.geojson": path})
    data = _data(payload)
    assert data.simplified is not None
    count = sum(len(r) for f in data.features for r in f["geometry"]["coordinates"])
    assert count <= MAX_VERTICES
    assert any("simplified" in note for note in payload.notes)


def test_text_join_value_is_refused(tmp_path: Path) -> None:
    table = tmp_path / "t.csv"
    table.write_text("name,v\nA,high\nB,low\n")
    with pytest.raises(UnprocessableError, match="'v' is not numeric"):
        _geometry(
            {"join": {"file": "t.csv", "on": "name", "value": "v"}},
            {"regions.geojson": _regions(tmp_path), "t.csv": table},
            bound=2,
        )


def test_text_value_column_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "sites.csv"
    path.write_text("lon,lat,mw\n1,2,big\n3,4,small\n")
    with pytest.raises(UnprocessableError, match="'mw' is not numeric"):
        _geometry({"value": "mw"}, {"sites.csv": path}, form="points")


def test_integer_and_float_join_keys_match(tmp_path: Path) -> None:
    sites = tmp_path / "sites.csv"
    sites.write_text("lon,lat,id\n1,2,1\n3,4,2\n")
    table = tmp_path / "t.csv"
    table.write_text("id,v\n1.0,5\n2.5,7\n")
    data = _data(
        _geometry(
            {
                "join": {"file": "t.csv", "on": "id", "value": "v"},
                "category": "id",
            },
            {"sites.csv": sites, "t.csv": table},
            form="points",
            bound=2,
        )
    )
    values = {f["properties"]["id"]: f["properties"]["v"] for f in data.features}
    assert values == {1: 5, 2: None}


def test_point_cap_note_without_value_says_first() -> None:
    points = gpd.GeoDataFrame(geometry=gpd.points_from_xy(range(MAX_VERTICES + 1), 0))
    notes: list[str] = []
    assert len(_cap_points(points, "point", None, notes)) == MAX_VERTICES
    assert notes == [f"kept the first {MAX_VERTICES} points"]
