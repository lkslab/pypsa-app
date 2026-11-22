"""The grid source: a NetCDF variable drawn as cells over the render seam."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import xarray as xr

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import GridData
from tests.backend.services.charts.inputs import (
    render_file_chart,
    square,
    write_geojson,
    write_grid,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload


def _grid(path: Path, query: dict[str, Any], **files: Path) -> ChartPayload:
    base = {"variable": "wind", "x": "lon", "y": "lat"}
    return render_file_chart("grid", {**base, **query}, {"wind.nc": path, **files})


def _data(payload: ChartPayload) -> GridData:
    assert isinstance(payload.data, GridData)
    return payload.data


def test_coordinates_and_values_with_default_mean(tmp_path: Path) -> None:
    payload = _grid(write_grid(tmp_path / "w.nc"), {})
    data = _data(payload)
    assert data.x == [0.5, 1.5, 2.5, 3.5]
    assert data.y == [10.5, 11.5, 12.5]
    # mean over time of 100*t + 10*j + i for t in {0, 1}
    assert data.values == [
        [50.0, 51.0, 52.0, 53.0],
        [60.0, 61.0, 62.0, 63.0],
        [70.0, 71.0, 72.0, 73.0],
    ]
    assert data.factor == 1
    assert data.bbox == (0.0, 10.0, 4.0, 13.0)
    assert "time: mean over 2" in payload.notes


def test_label_and_index_reductions(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "w.nc")
    by_label = _data(_grid(path, {"reduce": {"time": "2001"}}))
    by_index = _data(_grid(path, {"reduce": {"time": 0}}))
    assert by_label.values[0] == [100.0, 101.0, 102.0, 103.0]
    assert by_index.values[0] == [0.0, 1.0, 2.0, 3.0]
    summed = _data(_grid(path, {"reduce": {"time": "sum"}}))
    assert summed.values[0] == [100.0, 102.0, 104.0, 106.0]


def test_bbox_window_clips_to_the_frame(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "w.nc")
    data = _data(_grid(path, {"window": [1.0, 10.0, 3.0, 12.0]}))
    assert data.x == [1.5, 2.5]
    assert data.y == [10.5, 11.5]
    assert data.bbox == (1.0, 10.0, 3.0, 12.0)


def test_file_window_masks_cells_outside_the_shape(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "w.nc")
    shapes = write_geojson(
        tmp_path / "s.geojson",
        [("a", square(0.0, 10.0, 2.0, 12.0)), ("b", square(3.0, 12.0, 4.0, 13.0))],
    )
    payload = _grid(
        path,
        {"window": {"file": "s.geojson", "property": "name", "values": ["a"]}},
        **{"s.geojson": shapes},
    )
    data = _data(payload)
    assert data.bbox == (0.0, 10.0, 2.0, 12.0)
    assert data.x == [0.5, 1.5]
    assert data.y == [10.5, 11.5]
    assert all(v is not None for row in data.values for v in row)
    assert data.context is not None
    assert len(data.context) == 1

    narrow = _data(
        _grid(
            path,
            {"window": {"file": "s.geojson", "property": "name", "values": ["b"]}},
            **{"s.geojson": shapes},
        )
    )
    assert narrow.x == [3.5]
    assert narrow.y == [12.5]
    assert narrow.values == [[73.0]]


def test_mask_nulls_cells_whose_centre_is_outside(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "w.nc")
    triangle = [[0.0, 10.0], [4.0, 10.0], [0.0, 13.0], [0.0, 10.0]]
    shapes = write_geojson(tmp_path / "s.geojson", [("t", triangle)])
    data = _data(
        _grid(
            path,
            {"window": {"file": "s.geojson"}},
            **{"s.geojson": shapes},
        )
    )
    # Cell centres (3.5, 12.5) and (2.5, 12.5), (3.5, 11.5) lie beyond the hypotenuse.
    assert data.values[2][3] is None
    assert data.values[2][0] == 70.0
    assert data.values[0][0] == 50.0


def test_nan_cells_become_null(tmp_path: Path) -> None:
    import xarray as xr

    path = write_grid(tmp_path / "w.nc")
    ds = xr.load_dataset(path)
    ds["wind"][:, 0, 0] = float("nan")
    path2 = tmp_path / "nan.nc"
    ds.to_netcdf(path2)
    data = _data(_grid(path2, {}))
    assert data.values[0][0] is None
    assert data.values[0][1] == 51.0


def test_large_grid_is_coarsened_by_factor_two(tmp_path: Path) -> None:
    path = write_grid(
        tmp_path / "big.nc",
        lon=[0.2 + 0.4 * i for i in range(250)],
        lat=[0.2 + 0.4 * j for j in range(200)],
        times=1,
    )
    payload = _grid(path, {})
    data = _data(payload)
    assert data.factor == 2
    assert len(data.x) == 125
    assert len(data.y) == 100
    assert len(data.x) * len(data.y) <= 40_000
    # Block (0,0) averages cells (0,0),(1,0),(0,1),(1,1): values 0,1,10,11.
    assert data.values[0][0] == 5.5
    assert data.x[0] == pytest.approx(0.4)
    assert "coarsened \u00d72 to 40000 cells" in payload.notes


def test_projected_coordinates_are_refused(tmp_path: Path) -> None:
    path = write_grid(
        tmp_path / "p.nc", lon=[500000.0, 510000.0, 520000.0], lat=[1e6, 1.01e6]
    )
    with pytest.raises(UnprocessableError, match="reproject"):
        _grid(path, {})


def test_uneven_spacing_is_refused(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "u.nc", lon=[0.0, 1.0, 2.0, 5.0])
    with pytest.raises(UnprocessableError, match="spacing"):
        _grid(path, {})


@pytest.mark.parametrize(
    ("query", "match"),
    [
        ({"variable": "nope"}, "wind"),
        ({"reduce": {"depth": "mean"}}, "depth"),
        ({"reduce": {"time": "1999"}}, "1999"),
    ],
)
def test_unknown_variable_dimension_or_label_is_refused(
    tmp_path: Path, query: dict[str, Any], match: str
) -> None:
    with pytest.raises(UnprocessableError, match=match):
        _grid(write_grid(tmp_path / "w.nc"), query)


def test_title_and_unit_defaults(tmp_path: Path) -> None:
    path = write_grid(
        tmp_path / "w.nc", attrs={"long_name": "Wind speed", "units": "m/s"}
    )
    payload = _grid(path, {})
    assert payload.title == "Wind speed"
    assert payload.unit == "m/s"
    assert _grid(path, {"unit": "km/h"}).unit == "km/h"
    assert _data(payload).name == "Wind speed"

    bare = _grid(write_grid(tmp_path / "b.nc"), {"unit": "kWh"})
    assert bare.title == "wind"
    assert bare.unit == "kWh"


def test_render_loads_only_the_drawn_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_grid(tmp_path / "w.nc")
    other = xr.Dataset(
        {"big": (("lat", "lon"), np.zeros((3, 4)))},
        coords={"lat": [10.5, 11.5, 12.5], "lon": [0.5, 1.5, 2.5, 3.5]},
    )
    other.to_netcdf(path, mode="a")
    opened: list[xr.Dataset] = []
    real = xr.open_dataset

    def spy(*args: Any, **kwargs: Any) -> xr.Dataset:
        ds = real(*args, **kwargs)
        opened.append(ds)
        return ds

    monkeypatch.setattr(xr, "open_dataset", spy)
    _grid(path, {})
    assert len(opened) == 1
    assert opened[0]["wind"].variable._in_memory
    assert not opened[0]["big"].variable._in_memory


def test_concurrent_renders_both_succeed(tmp_path: Path) -> None:
    path = write_grid(tmp_path / "w.nc")
    results: list[object] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.extend(_data(_grid(path, {})).values for _ in range(5))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(results) == 10


def test_variable_and_dimensions_default_when_omitted(tmp_path: Path) -> None:
    payload = render_file_chart(
        "grid", {"credit": "ERA5"}, {"wind.nc": write_grid(tmp_path / "w.nc")}
    )
    data = _data(payload)
    assert data.x == [0.5, 1.5, 2.5, 3.5]
    assert data.y == [10.5, 11.5, 12.5]
