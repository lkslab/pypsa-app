"""The chart readers refuse GDAL virtual datasets that pull in other files."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.inputs.readers import open_raster, read_vector

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def outside(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "outside"
    root.mkdir()
    tif = root / "secret.tif"
    with rasterio.open(
        tif,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(0, 2, 1, 1),
    ) as dst:
        dst.write(np.array([[7, 7], [7, 7]], dtype="int16"), 1)
    geojson = root / "secret.geojson"
    geojson.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "secret"},
                        "geometry": {"type": "Point", "coordinates": [1.0, 1.0]},
                    }
                ],
            }
        )
    )
    return {"tif": tif, "geojson": geojson}


@pytest.fixture
def project(tmp_path: Path, outside: dict[str, Path]) -> dict[str, Path]:
    root = tmp_path / "project"
    root.mkdir()
    vrt = root / "map.tif"
    vrt.write_text(
        f"""<VRTDataset rasterXSize="2" rasterYSize="2">
  <SRS>EPSG:4326</SRS>
  <GeoTransform>0, 1, 0, 2, 0, -1</GeoTransform>
  <VRTRasterBand dataType="Int16" band="1">
    <SimpleSource>
      <SourceFilename relativeToVRT="0">{outside["tif"]}</SourceFilename>
      <SourceBand>1</SourceBand>
    </SimpleSource>
  </VRTRasterBand>
</VRTDataset>
"""
    )
    ogr_vrt = root / "shapes.geojson"
    ogr_vrt.write_text(
        f"""<OGRVRTDataSource>
  <OGRVRTLayer name="shapes">
    <SrcDataSource>{outside["geojson"]}</SrcDataSource>
    <SrcLayer>secret</SrcLayer>
  </OGRVRTLayer>
</OGRVRTDataSource>
"""
    )
    return {"tif": vrt, "geojson": ogr_vrt}


def test_virtual_raster_is_refused(project: dict[str, Path]) -> None:
    with (
        pytest.raises(UnprocessableError, match="GeoTIFF"),
        open_raster(project["tif"]) as src,
    ):
        src.read(1)


def test_virtual_vector_is_refused(project: dict[str, Path]) -> None:
    with pytest.raises(UnprocessableError, match="vector file"):
        read_vector(project["geojson"])


def test_plain_geotiff_still_reads(outside: dict[str, Path]) -> None:
    with open_raster(outside["tif"]) as src:
        assert src.read(1).tolist() == [[7, 7], [7, 7]]


def test_plain_geojson_still_reads(outside: dict[str, Path]) -> None:
    features = read_vector(outside["geojson"])
    assert features["name"].tolist() == ["secret"]


def test_sidecar_overview_is_ignored(tmp_path: Path, outside: dict[str, Path]) -> None:
    root = tmp_path / "project"
    root.mkdir()
    tif = root / "map.tif"
    with rasterio.open(
        tif,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(0, 2, 0.5, 0.5),
    ) as dst:
        dst.write(np.zeros((4, 4), dtype="int16"), 1)
    (root / "map.tif.ovr").write_text(
        f"""<VRTDataset rasterXSize="2" rasterYSize="2">
  <VRTRasterBand dataType="Int16" band="1">
    <SimpleSource>
      <SourceFilename relativeToVRT="0">{outside["tif"]}</SourceFilename>
      <SourceBand>1</SourceBand>
    </SimpleSource>
  </VRTRasterBand>
</VRTDataset>
"""
    )
    with open_raster(tif) as src:
        assert src.overviews(1) == []
        assert src.read(1, out_shape=(2, 2)).tolist() == [[0, 0], [0, 0]]
