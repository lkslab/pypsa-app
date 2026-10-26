"""The input maps that need no run: drawn from the app's dataset store and
framed on countries (`inputs/windows.py`, the store branch of
`resource_map.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from pypsa_app.backend.schemas.charts import (
    ResourceMapQuery,
    WindowBox,
    WindowCountries,
    WindowRegion,
)
from pypsa_app.backend.services.charts.cache import cache_key, file_version
from pypsa_app.backend.services.charts.inputs import resource_map, windows
from pypsa_app.backend.services.charts.inputs.resource_map import SOURCE
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.datasets.store import dataset_state
from tests.helpers.datasets import NUTS3_VERSION
from tests.helpers.rundata import FIXTURE
from tests.helpers.settings import settings_override
from tests.helpers.storedata import CUTOUT, NUTS3_REGIONS, write_demo_store
from tests.helpers.tiles import SyntheticTileStore

REPO = Path(__file__).resolve().parents[2]
SH = {"bbox": [7.5, 53.2, 11.6, 55.3]}


@pytest.fixture(autouse=True)
def demo_store(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))
    write_demo_store()


def _render(tiles: Any = None, **query: Any) -> dict[str, Any]:
    spec = SOURCE.render("map", ResourceMapQuery(**query), FIXTURE, tiles=tiles)
    return spec.model_dump()


def _series(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return list(spec["option"].get("series", []))


def test_the_default_countries_are_the_forks() -> None:
    config = REPO / "workflows" / "pypsa-eur" / "config" / "config.default.yaml"
    if not config.is_file():
        pytest.skip("the fork submodule is not checked out")
    assert windows.EUROPE == tuple(yaml.safe_load(config.read_text())["countries"])


def test_windows_frame_countries_inside_the_cutout() -> None:
    import shapely

    west, _south, _east, north = shapely.bounds(windows.focus_for(None).geometry)
    assert west >= -12.0
    assert north <= 72.0
    france = windows.store_window(
        WindowCountries(countries=["FR"]),
        windows.focus_for(WindowCountries(countries=["FR"])),
    )
    assert france.west > -6  # French Guiana falls away
    region = windows.focus_for(WindowRegion(region="es"))
    assert region.codes == ("ES",)
    assert windows.focus_for(WindowBox(bbox=(0, 0, 1, 1))).codes is None


def test_an_unknown_country_is_refused() -> None:
    with pytest.raises(ChartRenderError, match="no country ZZ"):
        windows.focus_for(WindowCountries(countries=["DE", "ZZ"]))


def test_built_up_paints_corine_urban_and_industry() -> None:
    spec = _render(layer="built_up", window=SH)
    rows = dict(spec["data"]["rows"])
    assert rows["urban"] > 0
    assert rows["industrial"] > 0
    assert any("dataset store" in n for n in spec["notes"])
    images = [s for s in _series(spec) if s.get("customKind") == "image"]
    assert len(images) == 1


def test_built_up_keeps_to_the_focus_countries() -> None:
    # Hamburg's industrial block lies in Germany: a Danish map paints none of it
    denmark = dict(
        _render(layer="built_up", window={"countries": ["DK"]})["data"]["rows"]
    )
    germany = dict(
        _render(layer="built_up", window={"countries": ["DE"]})["data"]["rows"]
    )
    assert germany["industrial"] > 0
    assert denmark["industrial"] == 0


def test_corine_colours_mirror_the_map_tokens() -> None:
    tokens = json.loads(
        (
            REPO / "frontend" / "app" / "src" / "lib" / "registry" / "chart-tokens.json"
        ).read_text()
    )
    for role in resource_map._CORINE_ROLES:
        assert tokens["light"]["map"][role.role] == role.light
        assert tokens["dark"]["map"][role.role] == role.dark


def test_cell_capacity_factor_keeps_onshore_cells_on_land() -> None:
    spec = _render(
        layer="cell_capacity_factor", tech="onwind", window={"countries": ["DE"]}
    )
    rows = spec["data"]["rows"]
    assert rows
    assert all(lon < 15 and 47 < lat < 56 for lon, lat, _ in rows)
    values = [v for _, _, v in rows]
    assert min(values) < max(values)  # it rises west to east
    assert any(CUTOUT in n for n in spec["notes"])


def test_offshore_cells_lie_at_sea_and_fold_onto_bottom_fixed() -> None:
    spec = _render(
        layer="cell_capacity_factor", tech="offwind", window={"countries": ["DE"]}
    )
    assert {v for _, _, v in spec["data"]["rows"]} == {42.0}
    assert any("bottom-fixed" in n for n in spec["notes"])


def test_solar_cells_without_irradiance_are_left_blank() -> None:
    """The SARAH-3 disk stops at 65°N and in the far north-east; the cutout
    reads 0% there, which is no data, not the bottom band."""
    import xarray as xr

    path = dataset_state("cell_capacity_factor", CUTOUT).files[
        "capacity_factor_solar.nc"
    ]
    with xr.open_dataarray(path) as raw:
        grid = raw.load()
    grid.where(grid.y < 54.5, 0.0).to_netcdf(path)
    spec = _render(
        layer="cell_capacity_factor", tech="solar", window={"countries": ["DE"]}
    )
    rows = spec["data"]["rows"]
    assert rows
    assert all(v > 0 and lat < 54.5 for _, lat, v in rows)
    assert any("SARAH-3" in n for n in spec["notes"])


def test_existing_plants_focus_on_the_countries() -> None:
    germany = _render(layer="existing_plants", window={"countries": ["DE"]})
    denmark = _render(layer="existing_plants", window={"countries": ["DK"]})
    both = _render(layer="existing_plants", window=SH)

    def capacity(spec: dict[str, Any]) -> float:
        return sum(row[1] for row in spec["data"]["rows"])

    # the CCGT due in 2030 is left out by the pinned filter, the North Sea
    # farm stands past the frame
    assert capacity(denmark) == pytest.approx(700.0)
    assert any("not yet in service" in n for n in denmark["notes"])
    assert capacity(germany) > capacity(denmark)
    # a bbox keeps every plant inside it, whatever its country
    assert capacity(both) > 0


def test_existing_grid_keeps_lines_with_an_end_in_the_focus() -> None:
    spec = _render(layer="existing_grid", window={"countries": ["DE"]})
    roles = {r[0]: r for r in spec["data"]["rows"]}
    # the German 380 kV line and the German-Danish 400 kV one; the Danish-only
    # line is left out
    assert roles["ac380"][1] == 2
    assert roles["ac220"][1] == 1
    assert roles["dc"][1] == 1
    # the prebuilt release's lengths are metres
    assert roles["ac380"][2] == pytest.approx(142, abs=1)
    assert any("300 kV and above" in n for n in spec["notes"])
    denmark = _render(layer="existing_grid", window={"countries": ["DK"]})
    assert {r[0]: r[1] for r in denmark["data"]["rows"]}["ac380"] == 2


def test_store_layers_draw_over_the_map_context() -> None:
    spec = _render(tiles=SyntheticTileStore(), layer="existing_grid", window=SH)
    assert any("map context" in n for n in spec["notes"])


def test_a_missing_dataset_says_so() -> None:
    folder = dataset_state("osm", "0.7").files["lines.csv"].parent
    (folder / "manifest.json").unlink()
    with pytest.raises(ChartRenderError, match="not in the app's dataset store"):
        _render(layer="existing_grid", window=SH)


def test_an_unknown_cutout_is_missing() -> None:
    with pytest.raises(ChartRenderError, match="europe-2018-era5"):
        _render(layer="cell_capacity_factor", cutout="europe-2018-era5")


def test_the_cache_key_follows_the_store_files() -> None:
    query = ResourceMapQuery(
        layer="existing_plants", window=WindowCountries(countries=["DE"])
    )
    files = SOURCE.files(query, FIXTURE)
    plants, config = files
    assert "cache/datasets/powerplants/0.8.1" in str(plants)
    # the pinned config's copy too: its powerplants_filter shapes the map
    assert config.name == "config.default.yaml"
    for changed in (plants, config):
        before = cache_key({"q": 1}, files, [file_version(p) for p in files])
        changed.write_text(changed.read_text() + "\n")
        after = cache_key({"q": 1}, files, [file_version(p) for p in files])
        assert before != after


def test_a_run_layer_frames_a_country_list_on_the_runs_shapes() -> None:
    spec = _render(layer="co2_storage", run="demo", window={"countries": ["de"]})
    assert spec["option"]
    with pytest.raises(ChartRenderError, match="none of FR"):
        _render(layer="co2_storage", run="demo", window={"countries": ["FR"]})


def test_population_fills_each_region_by_its_people_per_km2() -> None:
    spec = _render(layer="population", window={"countries": ["DE", "DK"]})
    assert spec["data"]["columns"] == [
        "region",
        "country",
        "name",
        "population",
        "area_km2",
        "people_per_km2",
    ]
    rows = {row[0]: row for row in spec["data"]["rows"]}
    assert set(rows) == {r[0] for r in NUTS3_REGIONS if r[2] in ("DE", "DK")}
    hamburg = rows["DE600"]
    assert hamburg[5] == pytest.approx(hamburg[3] / hamburg[4], rel=1e-3)
    # the densest of the German boxes, and the one without a figure kept
    densities = {k: r[5] for k, r in rows.items() if r[5] is not None}
    assert max(densities, key=densities.get) in ("DE600", "DK011")  # type: ignore[arg-type]
    assert rows["DEF0X"][3] is None
    visual = spec["option"]["visualMap"]
    assert visual["colorKey"] == {"dimension": "value", "value": "ramp:population"}
    assert visual["text"][-1] == "People per km²"
    labels = [p["label"] for p in visual["pieces"]]
    assert labels[0] == "No figure"
    edges = [p["gte"] for p in visual["pieces"] if "gte" in p and "lt" in p]
    assert edges == sorted(edges)
    [regions] = [s for s in _series(spec) if s["type"] == "map" and s.get("data")]
    tips = {d["name"]: d for d in regions["data"]}
    assert set(tips) >= {"DE600", "DK011"}
    notes = " ".join(spec["notes"])
    assert "6 NUTS3 regions" in notes
    assert "JRC ARDECO" in notes
    assert "1 regions have no population figure" in notes
    assert "40% by population, 60% by GDP" in notes


def test_population_tooltips_give_the_share_of_the_country() -> None:
    spec = _render(layer="population", window={"countries": ["DE"]})
    rows = {row[0]: row for row in spec["data"]["rows"]}
    assert set(rows) == {"DE600", "DEF02", "DEF0C", "DEF0X"}
    people = 1_850_000 + 247_000 + 200_000
    tips = json.dumps(spec["option"])
    assert "Hamburg (DE600): 1.9 million people" in tips
    assert f"{1_850_000 / people * 100:.0f}% of Germany" in tips
    # a bbox keeps every country's regions inside it
    box = _render(layer="population", window={"bbox": [8.0, 53.2, 12.0, 56.0]})
    assert {row[1] for row in box["data"]["rows"]} == {"DE", "DK"}


def test_population_cache_key_follows_the_store_files() -> None:
    query = ResourceMapQuery(layer="population")
    shapes, config = SOURCE.files(query, FIXTURE)
    assert f"cache/datasets/nuts3_population/{NUTS3_VERSION}" in str(shapes)
    assert config.name == "config.default.yaml"
