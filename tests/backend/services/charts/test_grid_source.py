"""The grid source: a NetCDF variable drawn as cells over the render seam."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import rasterio
import xarray as xr
from rasterio.transform import from_origin

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import GridData, GridQuery
from pypsa_app.backend.schemas.charts import GridChart
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.grid import GridSource
from tests.backend.services.charts.helpers import bound_over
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


def _tif(
    path: Path,
    data: np.ndarray,
    *,
    crs: str = "EPSG:4326",
    origin: tuple[float, float] = (0.0, 13.0),
    res: tuple[float, float] = (1.0, 1.0),
    nodata: float | None = None,
) -> Path:
    """Write `data` (bands, rows, cols) north-up with its top-left at `origin`."""
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=data.shape[1],
        width=data.shape[2],
        count=data.shape[0],
        dtype=data.dtype,
        crs=crs,
        transform=from_origin(origin[0], origin[1], res[0], res[1]),
        nodata=nodata,
    ) as dst:
        dst.write(data)
    return path


def _raster(path: Path, query: dict[str, Any], **files: Path) -> ChartPayload:
    return render_file_chart("grid", query, {path.name: path, **files})


def _capped_raster(path: Path, query: dict[str, Any], max_cells: int) -> ChartPayload:
    definition = parse_definition(
        {"source": "grid", "query": query, "files": [path.name]}
    )
    assert isinstance(definition, GridChart)
    return GridSource(max_cells=max_cells).render(
        definition, bound_over("files", {path.name: path})
    )


def _ramp(rows: int = 3, cols: int = 4) -> np.ndarray:
    return (np.arange(rows)[:, None] * 10.0 + np.arange(cols))[None].astype("float32")


def test_lonlat_raster_at_factor_one_keeps_its_exact_grid(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    data = _data(_raster(path, {}))
    assert data.x == pytest.approx([0.5, 1.5, 2.5, 3.5])
    assert data.y == pytest.approx([10.5, 11.5, 12.5])
    # Rows run south to north, so the file's last row comes first.
    assert data.values == [
        [20.0, 21.0, 22.0, 23.0],
        [10.0, 11.0, 12.0, 13.0],
        [0.0, 1.0, 2.0, 3.0],
    ]
    assert data.factor == 1
    assert data.bbox == pytest.approx((0.0, 10.0, 4.0, 13.0))


def test_window_snaps_outward_to_source_pixels(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    data = _data(_raster(path, {"window": [1.2, 10.2, 2.8, 11.8]}))
    assert data.x == pytest.approx([1.5, 2.5])
    assert data.y == pytest.approx([10.5, 11.5])
    assert data.values == [[21.0, 22.0], [11.0, 12.0]]


def test_projected_raster_arrives_in_lonlat_with_ascending_axes(
    tmp_path: Path,
) -> None:
    # 10 by 10 pixels of 10 km in EPSG:3035 around Germany.
    path = _tif(
        tmp_path / "p.tif",
        np.arange(100, dtype="float32").reshape(1, 10, 10),
        crs="EPSG:3035",
        origin=(4_300_000.0, 3_200_000.0),
        res=(10_000.0, 10_000.0),
    )
    data = _data(_raster(path, {}))
    assert data.x == sorted(data.x)
    assert data.y == sorted(data.y)
    assert 8 < data.x[0] < data.x[-1] < 13
    assert 49 < data.y[0] < data.y[-1] < 52
    assert data.factor == 1
    assert all(len(row) == len(data.x) for row in data.values)
    assert any(v is not None for row in data.values for v in row)


def test_large_raster_is_coarsened_with_factor_and_note(tmp_path: Path) -> None:
    path = _tif(
        tmp_path / "big.tif",
        np.zeros((1, 200, 250), dtype="float32"),
        origin=(0.0, 20.0),
        res=(0.4, 0.1),
    )
    payload = _raster(path, {})
    data = _data(payload)
    assert data.factor == 2
    assert len(data.x) * len(data.y) <= 40_000
    assert "coarsened \u00d72 to 40000 cells" in payload.notes


def test_coarsened_raster_keeps_its_last_column_and_row(tmp_path: Path) -> None:
    path = _tif(
        tmp_path / "odd.tif",
        np.ones((1, 401, 400), dtype="float32"),
        origin=(0.0, 40.1),
        res=(0.1, 0.1),
    )
    data = _data(_raster(path, {}))
    assert data.factor == 3
    assert len(data.x) == 134
    assert len(data.y) == 134
    assert data.x[-1] == pytest.approx((39.9 + 40.0) / 2)
    assert data.y[0] == pytest.approx(0.1)


def test_nodata_comes_back_null(tmp_path: Path) -> None:
    arr = _ramp()
    arr[0, 0, 0] = -9999.0
    path = _tif(tmp_path / "n.tif", arr, nodata=-9999.0)
    data = _data(_raster(path, {}))
    assert data.values[2][0] is None
    assert data.values[2][1] == 1.0


def test_bbox_window_clips_a_raster(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    data = _data(_raster(path, {"window": [1.0, 10.0, 3.0, 12.0]}))
    assert data.x == pytest.approx([1.5, 2.5])
    assert data.y == pytest.approx([10.5, 11.5])
    assert data.values == [[21.0, 22.0], [11.0, 12.0]]
    assert data.bbox == (1.0, 10.0, 3.0, 12.0)


def test_geometry_window_masks_a_raster(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    triangle = [[0.0, 10.0], [4.0, 10.0], [0.0, 13.0], [0.0, 10.0]]
    shapes = write_geojson(tmp_path / "s.geojson", [("t", triangle)])
    data = _data(
        _raster(path, {"window": {"file": "s.geojson"}}, **{"s.geojson": shapes})
    )
    assert data.values[0][0] == 20.0
    assert data.values[2][0] == 0.0
    assert data.values[2][3] is None


def test_band_selects_the_band(tmp_path: Path) -> None:
    arr = np.concatenate([_ramp(), _ramp() + 100.0])
    path = _tif(tmp_path / "b.tif", arr)
    assert _data(_raster(path, {})).values[2][0] == 0.0
    assert _data(_raster(path, {"band": 2})).values[2][0] == 100.0


def test_a_corrupt_tif_is_a_422(tmp_path: Path) -> None:
    path = tmp_path / "bad.tif"
    path.write_bytes(b"not a tiff")
    with pytest.raises(UnprocessableError, match="could not be read as a GeoTIFF"):
        _raster(path, {})


def test_unknown_band_names_the_band_count(tmp_path: Path) -> None:
    path = _tif(tmp_path / "b.tif", _ramp())
    with pytest.raises(UnprocessableError, match="1 band"):
        _raster(path, {"band": 3})


def test_band_is_refused_on_netcdf(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="band"):
        _grid(write_grid(tmp_path / "w.nc"), {"band": 1})


def test_window_outside_the_raster_is_refused(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    with pytest.raises(UnprocessableError, match="the window holds no grid cells"):
        _raster(path, {"window": [50.0, 50.0, 60.0, 60.0]})


def test_integer_raster_reads_nearest(tmp_path: Path) -> None:
    arr = (np.arange(12, dtype="uint8").reshape(1, 3, 4) + 1) * 10
    path = _tif(tmp_path / "i.tif", arr, nodata=255)
    data = _data(_raster(path, {}))
    assert data.values[2][0] == 10.0
    assert {v for row in data.values for v in row} == {float(v) for v in arr.ravel()}


def test_concurrent_raster_renders_succeed(tmp_path: Path) -> None:
    path = _tif(tmp_path / "a.tif", _ramp())
    results: list[object] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.extend(_data(_raster(path, {})).values for _ in range(5))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(results) == 20


def _codes(rows: int = 2, cols: int = 4) -> np.ndarray:
    """Codes 10, 20, 30, 40 by column, repeated down the rows."""
    return np.tile((np.arange(cols, dtype="uint8") + 1) * 10, (rows, 1))[None]


_CLASSES = [
    {"label": "Low", "codes": [10, 20], "color": "#112233"},
    {"label": "High", "codes": [40]},
]


def test_classed_read_maps_codes_to_indices_and_nulls_the_rest(tmp_path: Path) -> None:
    path = _tif(tmp_path / "c.tif", _codes(), origin=(0.0, 2.0), nodata=255)
    data = _data(_raster(path, {"classes": _CLASSES}))
    assert data.values == [[0.0, 0.0, None, 1.0]] * 2
    assert data.categories is not None
    assert [(c.label, c.color) for c in data.categories] == [
        ("Low", "#112233"),
        ("High", None),
    ]


def test_classed_nodata_is_null(tmp_path: Path) -> None:
    arr = _codes()
    arr[0, 1, 0] = 255
    path = _tif(tmp_path / "c.tif", arr, origin=(0.0, 2.0), nodata=255)
    data = _data(_raster(path, {"classes": _CLASSES}))
    assert data.values[0][0] is None
    assert data.values[1][0] == 0.0


def test_classed_coarsening_keeps_the_dominant_class(
    tmp_path: Path,
) -> None:
    # Each 2x2 block is three of one code and one stray, so only a mode keeps it.
    arr = np.array(
        [
            [10, 10, 40, 40],
            [10, 40, 40, 10],
            [40, 40, 10, 10],
            [10, 40, 10, 40],
        ],
        dtype="uint8",
    )[None]
    path = _tif(tmp_path / "c.tif", arr, origin=(0.0, 4.0), nodata=255)
    data = _data(_capped_raster(path, {"classes": _CLASSES}, max_cells=4))
    assert data.factor == 2
    # Rows run south to north.
    assert data.values == [[1.0, 0.0], [0.0, 1.0]]


def test_classes_are_refused_on_netcdf(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="classes"):
        _grid(write_grid(tmp_path / "w.nc"), {"classes": _CLASSES})


def test_classes_are_refused_on_a_float_raster(tmp_path: Path) -> None:
    path = _tif(tmp_path / "f.tif", _ramp())
    with pytest.raises(UnprocessableError, match="integer"):
        _raster(path, {"classes": _CLASSES})


@pytest.mark.parametrize(
    "extra",
    [{"bands": 4}, {"range": [0, 1]}],
)
def test_classes_with_bands_or_range_are_refused(extra: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="classes"):
        GridQuery(classes=_CLASSES, **extra)


def test_overlapping_codes_are_refused() -> None:
    with pytest.raises(ValueError, match="more than one class"):
        GridQuery(
            classes=[
                {"label": "a", "codes": [1, 2]},
                {"label": "b", "codes": [2]},
            ]
        )


def test_unset_band_and_classes_stay_out_of_the_dump() -> None:
    dumped = GridQuery().model_dump(mode="json")
    assert "band" not in dumped
    assert "classes" not in dumped


def _laea_codes() -> np.ndarray:
    """Codes in 2x2 blocks with a nodata hole, as an EPSG:3035 raster."""
    blocks = (np.arange(144, dtype="uint8").reshape(12, 12) % 3 + 1) * 10
    arr = np.kron(blocks, np.ones((2, 2), dtype="uint8"))
    arr[8:12, 9:13] = 255
    return arr[None]


_LAEA = {
    "crs": "EPSG:3035",
    "origin": (4_000_000.0, 3_000_000.0),
    "res": (10_000.0, 10_000.0),
    "nodata": 255,
}
_THREE_CLASSES = [
    {"label": "A", "codes": [10]},
    {"label": "B", "codes": [20]},
    {"label": "C", "codes": [30]},
]


def test_classed_read_at_factor_one_matches_the_continuous_footprint(
    tmp_path: Path,
) -> None:
    path = _tif(tmp_path / "c.tif", _laea_codes(), **_LAEA)
    plain = _data(_raster(path, {})).values
    classed = _data(_raster(path, {"classes": _THREE_CLASSES})).values
    assert [[v is None for v in r] for r in classed] == [
        [v is None for v in r] for r in plain
    ]
    for crow, prow in zip(classed, plain, strict=True):
        for c, p in zip(crow, prow, strict=True):
            if p is not None:
                assert c == p // 10 - 1


def test_classed_coarsening_keeps_a_mostly_nodata_block_null(
    tmp_path: Path,
) -> None:
    arr = np.full((4, 4), 255, dtype="uint8")
    arr[0, 0] = 10  # one valid pixel in the top-left block
    arr[2:, 2:] = 10  # a fully valid bottom-right block
    path = _tif(tmp_path / "c.tif", arr[None], origin=(0.0, 4.0), nodata=255)
    data = _data(_capped_raster(path, {"classes": _CLASSES}, max_cells=4))
    assert data.factor == 2
    # Rows run south to north.
    assert data.values == [[None, 0.0], [None, None]]
