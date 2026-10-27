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
from pypsa_app.backend.services.datasets import versions
from pypsa_app.backend.services.datasets.store import dataset_state
from tests.helpers.datasets import NUTS3_VERSION
from tests.helpers.rundata import FIXTURE
from tests.helpers.settings import settings_override
from tests.helpers.storedata import (
    CUTOUT,
    FOREST_AT,
    NUTS3_REGIONS,
    write_demo_store,
)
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
    for role in (*resource_map._CORINE_ROLES, *resource_map._LAND_GROUPS):
        assert tokens["light"]["map"][role.role] == role.light
        assert tokens["dark"]["map"][role.role] == role.dark
    for theme in ("light", "dark"):
        inks = resource_map._LAND_INKS[theme]
        assert tokens[theme]["map"]["lcExcluded"] == inks["excluded"]
        assert tokens[theme]["map"]["lcRing"] == inks["ring"]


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


def test_existing_plants_sum_wind_and_solar_when_a_wide_window_frames_countries() -> (
    None
):
    # three countries read at continent scale: the units summed per 30 km
    framed = _render(layer="existing_plants", window={"countries": ["DE", "FR", "PL"]})
    assert any("summed per 30 km" in n for n in framed["notes"])
    # the whole continent stays without: thousands of cells
    europe = _render(layer="existing_plants")
    assert any("left out at this scale" in n for n in europe["notes"])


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


def _ruled(**query: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    spec = _render(layer="land_cover", window=SH, **query)
    rows = {row[0]: row for row in spec["data"]["rows"]}
    return spec, rows


def _pixel(spec: dict[str, Any], lon: float, lat: float) -> tuple[int, ...]:
    import base64
    import io

    from PIL import Image

    [series] = [s for s in _series(spec) if s.get("customKind") == "image"]
    item = series["data"][0]
    west, north, east, south = item["value"]
    image = Image.open(io.BytesIO(base64.b64decode(item["light"].split(",")[1])))
    col = int((lon - west) / (east - west) * image.width)
    row = int((north - lat) / (north - south) * image.height)
    return image.getpixel((col, row))  # type: ignore[return-value]


def test_land_cover_hatches_what_onshore_wind_may_not_use() -> None:
    spec, rows = _ruled(tech="onwind")
    # forest and farmland open, the towns and the lake excluded
    assert not rows["lcForest"][2]
    assert rows["lcWater"][2]
    assert rows["urban"][2]
    assert rows["ring"][1] > 0  # the 1 km around Kiel and Hamburg
    shares = rows["open"][1] + rows["excluded"][1] + rows["ring"][1]
    assert shares == pytest.approx(1.0, abs=1e-3)
    labels = [d["name"] for d in spec["option"]["legend"]["data"]]
    assert "Excluded for onshore wind (land type)" in labels
    ring = "Excluded for onshore wind (within 1 km of built-up land)"
    assert ring in labels
    notes = " ".join(spec["notes"])
    assert "open to onshore wind" in notes
    assert "Natura 2000" in notes
    # the forest is painted solid, the sea along the top left to the map
    assert _pixel(spec, *FOREST_AT)[3] > 200
    north = _render(
        layer="land_cover", tech="onwind", window={"bbox": [8.0, 55.0, 11.0, 55.85]}
    )
    assert _pixel(north, 10.0, 55.835)[3] == 0  # the strip of CORINE sea


def test_land_cover_for_solar_excludes_forest_and_keeps_towns() -> None:
    spec, rows = _ruled(tech="solar")
    assert rows["lcForest"][2]
    assert not rows["urban"][2]
    assert rows["ring"][1] == 0
    labels = [d["name"] for d in spec["option"]["legend"]["data"]]
    assert "Excluded for solar (land type)" in labels
    assert not any("1 km" in label for label in labels)
    # the forest is faded under stripes: lighter than the open one
    assert _pixel(spec, *FOREST_AT)[3] < 200


def test_land_cover_refuses_offshore_wind() -> None:
    with pytest.raises(ChartRenderError, match="no land-cover rule"):
        _ruled(tech="offwind")


def test_land_cover_follows_the_pinned_rule() -> None:
    _, before = _ruled(tech="solar")
    config = SOURCE.files(ResourceMapQuery(layer="land_cover", tech="solar"), FIXTURE)[
        1
    ]
    text = config.read_text().replace(
        "corine: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12,", "corine: [1, 2, 3, 4, 5,"
    )
    config.write_text(text)
    versions.clear_memo()
    _, after = _ruled(tech="solar")
    # farmland is no longer allowed
    assert after["excluded"][1] > before["excluded"][1]


def _sites(spec: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {
        s["name"]: s["data"]
        for s in _series(spec)
        if s.get("colorKey", {}).get("dimension") == "industry_sector"
    }


def test_industry_sites_are_coloured_by_sector_and_sized_by_co2() -> None:
    spec = _render(layer="industry_sites", window={"countries": ["DE"]})
    sites = _sites(spec)
    assert set(sites) == {"Iron and steel", "Cement and lime", "Food and drink"}
    assert set(spec["carriers"]) == set(sites)
    # the smallest sector draws first, so the largest lies on top
    assert list(sites)[-1] == "Iron and steel"
    (steel,) = sites["Iron and steel"]
    (cement,) = sites["Cement and lime"]
    assert steel["symbolSize"] > cement["symbolSize"]
    assert "6.0 Mt CO2 (2025, EU ETS)" in steel["name"]
    # the Danish refinery stands outside Germany
    assert "Refining" not in sites
    rows = {row[0]: row for row in spec["data"]["rows"]}
    assert rows["Iron and steel"][1:] == [6.0, 1]
    notes = " ".join(spec["notes"])
    assert "3 industrial sites, 7.0 Mt CO2 in view" in notes
    assert "EU ETS verified emissions of 2025" in notes
    assert "power and heat plants left out (9.0 Mt)" in notes
    assert "200 kt of combustion with no economic activity" in notes


def test_industry_sites_name_their_countries_towns_above_the_circles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shapely

    asked: list[dict[str, Any]] = []
    real = resource_map.osm.context_for

    def spy(window: Any, store: Any, **kwargs: Any) -> Any:
        asked.append(kwargs)
        return real(window, store, **kwargs)

    monkeypatch.setattr(resource_map.osm, "context_for", spy)
    _render(
        tiles=SyntheticTileStore(), layer="industry_sites", window={"countries": ["DE"]}
    )
    within = asked[-1]["within"]
    assert asked[-1]["labelled"]
    # Berlin and the sea off Kiel are in, Strasbourg across the Rhine is not
    assert shapely.contains_xy(
        within, [13.4, 10.2, 7.75], [52.5, 54.47, 48.58]
    ).tolist() == [
        True,
        True,
        False,
    ]
    # a town's name stays readable over the circles of its plants (a bbox
    # names every town in it, the synthetic ones included)
    spec = _render(tiles=SyntheticTileStore(), layer="industry_sites", window=SH)
    (place,) = [s for s in _series(spec) if s.get("mapRole") == "place"]
    sites = [
        s
        for s in _series(spec)
        if s.get("colorKey", {}).get("dimension") == "industry_sector"
    ]
    assert sites
    assert all(s["z"] < place["z"] for s in sites)
    assert asked[-1]["within"] is None
    # the continent keeps to its sites and borders
    _render(tiles=SyntheticTileStore(), layer="industry_sites")
    assert asked[-1] == {"labelled": False, "within": None}


def _size_key(spec: dict[str, Any]) -> list[tuple[str, float]]:
    (group,) = [g for g in spec["option"].get("graphic", []) if g["role"] == "sizeKey"]
    rings = [c["shape"]["r"] for c in group["children"] if c["role"] == "sizeKeyRing"]
    labels = [
        c["style"]["text"] for c in group["children"] if c["role"] == "sizeKeyText"
    ]
    (title,) = [c for c in group["children"] if c["role"] == "sizeKeyTitle"]
    assert title["style"]["text"] == "CO2 per site"
    return list(zip(labels, rings, strict=True))


def test_industry_sites_carry_a_key_to_their_circle_sizes() -> None:
    spec = _render(layer="industry_sites", window={"countries": ["DE"]})
    key = _size_key(spec)
    # a decade apart, the largest under the 6 Mt steelworks, none under the
    # 30 kt bakery
    assert [label for label, _ in key] == ["5 Mt", "500 kt", "50 kt"]
    radii = [r for _, r in key]
    assert radii == sorted(radii, reverse=True)
    (steel,) = _sites(spec)["Iron and steel"]
    assert 2 * radii[0] < steel["symbolSize"]
    # at continent scale the key reaches down to the 50 kt floor
    continent = [label for label, _ in _size_key(_render(layer="industry_sites"))]
    assert continent == ["5 Mt", "500 kt", "50 kt"]


def test_industry_sites_at_continent_scale_drop_the_smallest() -> None:
    spec = _render(layer="industry_sites")
    sites = _sites(spec)
    # the 30 kt bakery is under the continent's floor but counts in the totals
    assert "Food and drink" not in sites
    assert any("of 50 kt or more drawn" in n for n in spec["notes"])
    assert "Oil and gas extraction" in sites


def test_industry_sites_in_a_bbox_take_gb_from_the_naei() -> None:
    spec = _render(layer="industry_sites", window={"bbox": [-6.0, 50.0, 12.0, 56.0]})
    sites = _sites(spec)
    names = [p["name"] for points in sites.values() for p in points]
    assert any("Port Talbot" in n and "(2024, NAEI)" in n for n in names)
    assert any("Kalundborg" in n for n in names)
    notes = " ".join(spec["notes"])
    assert "GB from the NAEI point sources of 2024" in notes


def test_industry_sites_name_the_countries_outside_the_ets() -> None:
    spec = _render(layer="industry_sites", window={"countries": ["DE", "AL"]})
    assert any("no site data for AL" in n for n in spec["notes"])


def test_industry_sites_in_a_bbox_name_no_country_totals() -> None:
    spec = _render(layer="industry_sites", window=SH)
    notes = " ".join(spec["notes"])
    assert "power and heat plants left out;" in notes
    assert "9.0 Mt" not in notes
