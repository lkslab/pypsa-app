"""The window resolver: a figure's frame, mask and context shapes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
import shapely

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import FileWindow
from pypsa_app.backend.services.charts.inputs.window import Frame, resolve_window

if TYPE_CHECKING:
    from pathlib import Path

DEFAULT_BBOX = (0.0, 0.0, 10.0, 10.0)


def _square(west: float, south: float, size: float = 1.0) -> dict:
    ring = [
        [west, south],
        [west + size, south],
        [west + size, south + size],
        [west, south + size],
        [west, south],
    ]
    return {"type": "Polygon", "coordinates": [ring]}


@pytest.fixture
def regions(tmp_path: Path) -> dict[str, Path]:
    collection = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"id": "a"}, "geometry": _square(0, 0)},
            {"type": "Feature", "properties": {"id": "b"}, "geometry": _square(3, 4)},
        ],
    }
    path = tmp_path / "regions.geojson"
    path.write_text(json.dumps(collection))
    return {"regions.geojson": path}


def test_no_window_is_the_default_bbox() -> None:
    assert resolve_window(None, {}, DEFAULT_BBOX) == Frame(DEFAULT_BBOX)


def test_bbox_window_is_returned_as_given() -> None:
    frame = resolve_window((1.0, 2.0, 3.0, 4.0), {}, DEFAULT_BBOX)
    assert frame == Frame((1.0, 2.0, 3.0, 4.0))
    assert frame.mask is None


def test_inverted_bbox_is_rejected() -> None:
    with pytest.raises(UnprocessableError, match="west<east"):
        resolve_window((3.0, 2.0, 1.0, 4.0), {}, DEFAULT_BBOX)


def test_file_window_frames_the_union_of_its_shapes(regions: dict[str, Path]) -> None:
    frame = resolve_window(FileWindow(file="regions.geojson"), regions, DEFAULT_BBOX)
    assert frame.bbox == (0.0, 0.0, 4.0, 5.0)
    assert frame.mask is not None
    assert shapely.box(0, 0, 1, 1).within(frame.mask)
    assert frame.context is not None
    assert len(frame.context) == 2


def test_property_filter_keeps_only_the_matching_shapes(
    regions: dict[str, Path],
) -> None:
    window = FileWindow(file="regions.geojson", property="id", values=["b"])
    frame = resolve_window(window, regions, DEFAULT_BBOX)
    assert frame.bbox == (3.0, 4.0, 4.0, 5.0)
    assert frame.mask is not None
    assert not frame.mask.intersects(shapely.box(0, 0, 1, 1))
    assert frame.context is not None
    assert len(frame.context) == 1


def test_unknown_property_names_the_properties(regions: dict[str, Path]) -> None:
    window = FileWindow(file="regions.geojson", property="nope", values=["a"])
    with pytest.raises(UnprocessableError, match="Properties: id"):
        resolve_window(window, regions, DEFAULT_BBOX)


def test_filter_selecting_nothing_is_rejected(regions: dict[str, Path]) -> None:
    window = FileWindow(file="regions.geojson", property="id", values=["zzz"])
    with pytest.raises(UnprocessableError, match="selects no features"):
        resolve_window(window, regions, DEFAULT_BBOX)
