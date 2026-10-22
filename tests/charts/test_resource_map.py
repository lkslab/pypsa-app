"""The resource map: a run's input layer as polygons on its land outline."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, cast

import pytest

from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartSpec,
    ResourceMapQuery,
)
from pypsa_app.backend.services.charts.cache import cache_key, file_version
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.directive import (
    chart_directive,
    directive_networks,
    parse_chart_directives,
)
from pypsa_app.backend.services.charts.inputs.files import layer_files
from pypsa_app.backend.services.charts.inputs.resource_map import (
    OFFLINE_NOTE,
    SOURCE,
)
from pypsa_app.backend.services.charts.registry import input_files, render_input
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from tests.helpers.settings import settings_override
from tests.helpers.tiles import SyntheticTileStore

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "inputs" / "demo"
"""A Schleswig-Holstein slice of a Germany run's files, `resources/demo/` + `data/`."""

SH = {"bbox": [7.5, 53.2, 11.6, 55.3]}
WIDE = {"bbox": [-2.0, 47.0, 18.0, 58.0]}


def _render(**query: object) -> tuple[ChartDefinition, ChartSpec]:
    definition = parse_definition("resource_map", None, {"run": "demo", **query}, [])
    return definition, render_input(definition, FIXTURE)


def test_co2_storage_draws_a_series_per_kind_over_the_land_outline() -> None:
    definition, spec = _render(layer="co2_storage")
    assert definition.form == "map"
    assert definition.networks == []
    option = spec.option
    geo = option["geo"]
    assert [g["map"] for g in geo] == ["outline"]  # a narrow window: no backdrop
    names = [s["name"] for s in option["series"]]
    assert names[0] == "not counted"  # hollow first, counted sites on top
    assert set(names) <= {"not counted", "gas field", "oil field", "saline aquifer"}
    assert set(spec.maps) == {"outline", *(f"layer:{n}" for n in names)}
    for entry in option["series"]:
        assert entry["type"] == "map"
        assert entry["colorKey"] == {
            "dimension": "storage_kind",
            "value": entry["name"],
        }
        assert entry["boundingCoords"] == geo[0]["boundingCoords"]
        assert entry["aspectScale"] == geo[0]["aspectScale"]
        features = spec.maps[f"layer:{entry['name']}"]["features"]
        assert [f["properties"]["name"] for f in features] == [
            d["name"] for d in entry["data"]
        ]
    hollow = option["series"][0]
    assert hollow["itemStyle"]["areaColor"] == "rgba(0,0,0,0)"
    assert hollow["itemStyle"]["borderWidth"] == 1.0  # an outline is all it has
    assert all(d["value"] is None for d in hollow["data"])
    counted = [s for s in option["series"] if s["name"] != "not counted"]
    assert all(d["value"] > 0 for s in counted for d in s["data"])
    assert option["legend"]["data"] == names
    assert spec.unit == "Mt CO₂"
    assert spec.carriers["gas field"].nice_name == "Depleted gas field"
    assert spec.data is not None
    assert spec.data.columns == ["name", "kind", "value"]
    assert len(spec.data.rows) == sum(len(s["data"]) for s in option["series"])
    json.dumps(spec.model_dump(mode="json"))


def test_the_window_frames_the_whole_model_by_default_with_its_aspect() -> None:
    _, spec = _render(layer="co2_storage")
    (west, north), (east, south) = spec.option["geo"][0]["boundingCoords"]
    scale = spec.option["geo"][0]["aspectScale"]
    # the client sizes the card by this: the window's height over its width
    assert spec.option["windowAspect"] == pytest.approx(
        (north - south) / ((east - west) * scale), abs=1e-3
    )
    assert spec.option["frame"] == {"top": 8, "bottom": 8, "left": 8, "right": 8}
    geo = spec.option["geo"][0]
    (west, north), (east, south) = geo["boundingCoords"]
    assert west < 7.5 < 11.6 < east
    assert south < 53.5 < 55 < north
    # a window at 54 N is narrower than ECharts' default 0.75
    assert 0.55 < geo["aspectScale"] < 0.62
    assert 240 <= spec.height <= 560


def test_a_bbox_window_clips_and_a_region_names_a_country() -> None:
    _, boxed = _render(layer="co2_storage", window={"bbox": [8.0, 53.5, 9.0, 54.5]})
    (west, north), (east, south) = boxed.option["geo"][0]["boundingCoords"]
    assert west < 8.0 < 9.0 < east
    assert south < 53.5 < 54.5 < north
    assert any("outside the window" in n for n in boxed.notes)
    for name, collection in boxed.maps.items():
        for feature in collection["features"]:
            xs = [x for part in _rings(feature["geometry"]) for x, _ in part]
            assert all(west - 1e-6 <= x <= east + 1e-6 for x in xs), name
    _, country = _render(layer="co2_storage", window={"region": "DE"})
    assert (
        country.option["geo"][0]["boundingCoords"]
        != boxed.option["geo"][0]["boundingCoords"]
    )
    with pytest.raises(ChartRenderError, match="no country or model region"):
        _render(layer="co2_storage", window={"region": "XX"})


def _rings(geometry: dict[str, Any]) -> list[list[list[float]]]:
    if geometry["type"] == "Polygon":
        return cast("list[list[list[float]]]", geometry["coordinates"])
    return [ring for polygon in geometry["coordinates"] for ring in polygon]


def test_regions_draw_as_borders_only_beneath_the_sites() -> None:
    _, spec = _render(layer="co2_storage", regions=True)
    geo = spec.option["geo"]
    assert [g["map"] for g in geo] == ["outline", "regions"]
    assert geo[1]["itemStyle"]["areaColor"] == "transparent"
    assert spec.maps["regions"]["features"]


def test_salt_caverns_shade_one_layer_by_storage_per_area() -> None:
    _, spec = _render(layer="salt_caverns", window=SH)
    bar = spec.option["visualMap"]
    assert bar["calculable"] is False
    assert bar["text"][1] == "0 GWh/km²"
    assert bar["text"][0].endswith(" GWh/km²")
    assert bar["text"][0].split(" ")[0] == f"{bar['max']:,.0f}"
    option = spec.option
    (series,) = option["series"]
    assert series["name"] == "salt caverns"
    assert "colorKey" not in series
    assert all(d["value"] > 0 for d in series["data"])
    ramp = option["visualMap"]
    assert ramp["colorKey"] == {"dimension": "value", "value": "sequential"}
    assert ramp["min"] == 0.0
    assert ramp["unit"] == "GWh/km²"
    assert "legend" not in option
    assert spec.unit == "GWh/km²"
    assert spec.carriers == {}
    # the colour bar gets room under the map
    assert option["geo"][0]["bottom"] > 8


def test_a_missing_file_says_the_cluster_keeps_it(tmp_path: Path) -> None:
    (tmp_path / "resources").mkdir()
    with pytest.raises(ChartRenderError, match="not on this machine"):
        layer_files(tmp_path, "", "co2_storage")
    with pytest.raises(ChartRenderError, match="not a plain run name"):
        layer_files(tmp_path, "../x", "co2_storage")


def test_the_definition_takes_no_networks_and_its_directive_names_none() -> None:
    definition = parse_definition("resource_map", None, {"layer": "co2_storage"}, [])
    assert definition.query == {"layer": "co2_storage"}
    directive = chart_directive(definition)
    assert "networks" not in directive
    (parsed,) = parse_chart_directives(directive)
    assert parsed.attrs == {
        "source": "resource_map",
        "query": '{"layer":"co2_storage"}',
    }
    assert directive_networks(parsed.attrs) == []
    assert default_title(definition) == "CO2 storage sites"
    with pytest.raises(ChartRenderError, match="leave networks empty"):
        parse_definition("resource_map", None, {"layer": "co2_storage"}, ["a.record"])
    with pytest.raises(ChartRenderError, match="layer"):
        parse_definition("resource_map", None, {}, [])


def test_the_cache_keys_on_the_files_read(tmp_path: Path) -> None:
    definition = ChartDefinition(
        source="resource_map",
        form="map",
        query={"layer": "co2_storage", "run": "demo"},
        networks=[],
    )
    files = input_files(definition, FIXTURE)
    assert files == SOURCE.files(
        ResourceMapQuery(layer="co2_storage", run="demo"), FIXTURE
    )
    assert files[0].name == "co2_sequestration_potentials.geojson"
    before = cache_key({"q": 1}, files, [file_version(p) for p in files])
    copy = tmp_path / "f.geojson"
    copy.write_bytes(files[0].read_bytes())
    stat = copy.stat()
    os.utime(copy, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    touched = [file_version(copy), *(file_version(p) for p in files[1:])]
    assert cache_key({"q": 1}, [copy, *files[1:]], touched) != before
    time.sleep(0)  # keep the mtime arithmetic honest on fast filesystems


def test_the_cli_writes_a_gallery_doc(tmp_path: Path) -> None:
    from pypsa_app.backend.services.charts.inputs.resource_map import main

    out = tmp_path / "doc.json"
    main(
        [
            "--workdir",
            str(FIXTURE),
            "--run",
            "demo",
            "--layer",
            "co2_storage",
            "--bbox",
            *(str(v) for v in SH["bbox"]),
            "--regions",
            "--case",
            "co2-sh",
            "--out",
            str(out),
        ]
    )
    doc = json.loads(out.read_text())
    assert doc["case"] == "co2-sh"
    assert doc["networks"] == []
    assert doc["spec"]["source"] == "resource_map"


def _with_context(**query: object) -> ChartSpec:
    model = ResourceMapQuery.model_validate({"run": "demo", **query})
    return SOURCE.render("map", model, FIXTURE, tiles=SyntheticTileStore())


def test_the_map_context_draws_under_the_sites_and_the_towns_over_them() -> None:
    spec = _with_context(layer="co2_storage", window=SH, regions=True)
    option = spec.option
    assert [g["map"] for g in option["geo"]] == ["land", "regions"]
    assert option["geo"][0]["mapRole"] == "land"
    assert "outline" not in spec.maps
    roles = [s.get("mapRole") for s in option["series"]]
    kinds = [s["name"] for s in option["series"] if "mapRole" not in s]
    assert roles[:3] == ["water", "forest", "builtUp"]
    assert roles[3:12] == [
        "river",
        "trunkCasing",
        "trunk",
        "motorwayCasing",
        "motorway",
        "rail",
        "coast",
        "stateBorder",
        "countryBorder",
    ]
    assert roles[12 : 12 + len(kinds)] == [None] * len(kinds)
    assert roles[-1] == "place"
    for entry in option["series"]:
        if "mapRole" not in entry:
            assert entry["z"] == 3
            assert entry["itemStyle"]["opacity"] < 1  # the context shows through
            continue
        assert entry["silent"] is True
        assert entry["tooltip"] == {"show": False}
        assert entry["legendHoverLink"] is False
        if entry["type"] == "lines":
            assert entry["coordinateSystem"] == "geo"
            assert entry["polyline"] is True
            # ECharts' half-opacity default is overridden; a casing is translucent
            casing = entry["mapRole"].endswith("Casing")
            assert (entry["lineStyle"]["opacity"] == 1) is not casing
            # borders and the coast run over the data, roads and rivers under it
            over = entry["mapRole"] in {"coast", "stateBorder", "countryBorder"}
            assert entry["z"] == (4 if over else 2)
            if entry["mapRole"] == "countryBorder":
                assert entry["lineStyle"]["width"] == pytest.approx(0.9 * 1.6)  # z9
            if entry["mapRole"] == "coast":  # a hairline at every zoom
                assert entry["lineStyle"]["width"] == pytest.approx(0.6)
        elif entry["type"] == "map":
            assert entry["map"] == f"osm:{entry['mapRole']}"
            assert entry["boundingCoords"] == option["geo"][0]["boundingCoords"]
            assert entry["z"] == 1
        else:
            assert entry["type"] == "scatter"
            assert entry["labelLayout"] == {"hideOverlap": True}
            assert [d["name"] for d in entry["data"]] == ["Capital", "Port"]
            capital, port = entry["data"]
            assert capital["symbolSize"] > port["symbolSize"]
            assert capital["label"]["fontWeight"] > port["label"]["fontWeight"]
            assert capital["label"]["opacity"] == 1
    assert option["legend"]["data"] == kinds
    assert {"osm:water", "osm:forest", "osm:builtUp", "land"} <= set(spec.maps)
    assert "map context: OSM z9" in " ".join(spec.notes)
    json.dumps(spec.model_dump(mode="json"))


def test_a_shaded_layer_keeps_its_colour_bar_on_the_sites_only() -> None:
    spec = _with_context(layer="salt_caverns", window=SH)
    series = spec.option["series"]
    shaded = [i for i, s in enumerate(series) if "mapRole" not in s]
    assert spec.option["visualMap"]["seriesIndex"] == shaded


def test_a_dead_tile_server_draws_the_map_bare_and_keeps_it_out_of_the_cache() -> None:
    model = ResourceMapQuery.model_validate({"run": "demo", "layer": "co2_storage"})
    coords = (9, 266, 160)
    store = SyntheticTileStore(broken=frozenset({coords}))
    spec = SOURCE.render("map", model, FIXTURE, tiles=store)
    assert OFFLINE_NOTE in spec.notes
    assert [g["map"] for g in spec.option["geo"]] == ["outline"]
    assert not any("mapRole" in s for s in spec.option["series"])
    # the suite's default store is none: bare, and not offline
    bare = SOURCE.render("map", model, FIXTURE)
    assert OFFLINE_NOTE not in bare.notes
    assert "map context" not in " ".join(bare.notes)
    settings_override(osm_tiles_url="https://tiles.test/build")
    definition = ChartDefinition(
        source="resource_map",
        form="map",
        query={"layer": "co2_storage", "run": "demo"},
        networks=[],
    )
    from pypsa_app.backend.services.charts import cache as cache_module

    served: list[ChartSpec] = []

    def compute() -> ChartSpec:
        served.append(spec)
        return spec

    files = input_files(definition, FIXTURE)
    first = cache_module.cached_file_spec(
        {"q": "offline"}, files, compute, keep=lambda s: OFFLINE_NOTE not in s.notes
    )
    second = cache_module.cached_file_spec(
        {"q": "offline"}, files, compute, keep=lambda s: OFFLINE_NOTE not in s.notes
    )
    assert first is spec
    assert second is spec
    assert len(served) == 2  # computed twice: never stored


# --- the weather-cell, plant and grid layers (the synthetic demo run) ---


def _layer(demo_run: Path, **query: object) -> ChartSpec:
    definition = parse_definition("resource_map", None, {"run": "demo", **query}, [])
    source_query = ResourceMapQuery.model_validate(definition.query)
    return SOURCE.render("map", source_query, demo_run, tiles=SyntheticTileStore())


def test_capacity_factor_draws_cells_under_five_bands_and_prints_values_at_region_scale(
    demo_run: Path,
) -> None:
    spec = _layer(demo_run, layer="capacity_factor", window=SH)
    option = spec.option
    cells = [s for s in option["series"] if s.get("customKind") == "cells"]
    assert len(cells) == 1
    series = cells[0]
    assert series["type"] == "custom"
    assert series["coordinateSystem"] == "geo"
    assert series["cellSize"] == pytest.approx(0.3)
    assert series["cellWindow"][0] == pytest.approx(SH["bbox"][0], abs=0.3)
    assert series["cellBorder"] == pytest.approx(0.8)  # region scale
    item = series["data"][0]
    assert len(item["value"]) == 4
    assert (
        item["name"].endswith("% of the cell open to onshore wind")
        or "no land open" in item["name"]
    )
    labelled = [d for d in series["data"] if "label" in d]
    assert labelled
    assert all(d["label"].isdigit() for d in labelled)
    # the coast, borders (4) and towns (5) draw over the cells
    assert series["z"] == 3
    faded = [d for d in series["data"] if d["value"][3] < 0.5]
    assert faded  # the shut column
    assert all("label" not in d for d in faded)
    visual = option["visualMap"]
    assert visual["type"] == "piecewise"
    assert visual["seriesIndex"] == [option["series"].index(series)]
    assert visual["colorKey"] == {"dimension": "value", "value": "ramp:onwind"}
    assert visual["showLabel"] is True
    # the title before the bands, the fade after them
    assert visual["text"] == ["faded: no land open to onshore wind", "Capacity factor"]
    labels = [p["label"] for p in visual["pieces"]]
    assert len(labels) == 5
    assert labels[0].startswith("under ")
    assert labels[-1].endswith("% and over")
    assert "legend" not in option
    assert option["frame"]["bottom"] == 48  # a gap between the map and its key
    assert spec.data is not None
    assert spec.data.columns[2] == "capacity_factor"
    assert any("weather cells of 0.3°" in n for n in spec.notes)
    # the continent: no printed values, the solar ramp for solar
    wide = _layer(demo_run, layer="capacity_factor", tech="solar", window=WIDE)
    series = next(s for s in wide.option["series"] if s.get("customKind") == "cells")
    assert not any("label" in d for d in series["data"])
    assert series["cellBorder"] < 0.8  # a continent's cells are a few px wide
    assert wide.option["visualMap"]["colorKey"]["value"] == "ramp:solar"
    assert any("print on the cells at region scale" in n for n in wide.notes)
    assert (
        default_title(
            parse_definition(
                "resource_map", None, {"layer": "capacity_factor", "tech": "solar"}, []
            )
        )
        == "Capacity factor, solar"
    )


def test_land_availability_is_an_image_at_region_scale_and_cells_beyond(
    demo_run: Path,
) -> None:
    region = _layer(demo_run, layer="land_availability", window=SH)
    images = [s for s in region.option["series"] if s.get("customKind") == "image"]
    assert len(images) == 1
    image = images[0]
    assert image["mapRole"] == "raster"
    assert image["silent"] is True
    item = image["data"][0]
    assert item["light"].startswith("data:image/png;base64,")
    assert item["dark"].startswith("data:image/png;base64,")
    west, north, east, south = item["value"]
    assert west == pytest.approx(SH["bbox"][0], abs=0.3)
    assert north > south
    assert east > west
    assert "visualMap" not in region.option
    # the image's key: empty stand-in series in the open and Natura colours
    legend = region.option["legend"]
    assert legend["selectedMode"] is False
    assert legend["data"][0] == {"name": "Open to onshore wind"}
    assert legend["data"][1]["name"] == "Natura 2000, excluded"
    assert legend["data"][1]["icon"].startswith("path://")
    keys = [
        s for s in region.option["series"] if s["type"] == "scatter" and s["data"] == []
    ]
    assert [(s["name"], s["mapRole"]) for s in keys] == [
        ("Open to onshore wind", "open"),
        ("Natura 2000, excluded", "natura"),
    ]
    assert region.carriers["Natura 2000, excluded"].nice_name == "Natura 2000, excluded"
    assert any("Natura 2000 (hatched)" in n for n in region.notes)
    continent = _layer(demo_run, layer="land_availability", window=WIDE)
    cells = next(
        s for s in continent.option["series"] if s.get("customKind") == "cells"
    )
    assert all(0 <= d["value"][2] <= 100 for d in cells["data"])
    pieces = continent.option["visualMap"]["pieces"]
    assert pieces[0] == {"lte": 0, "label": "Excluded", "mapRole": "excluded"}
    assert [p["label"] for p in pieces[1:]] == [
        "0–20%",  # noqa: RUF001
        "20–40%",  # noqa: RUF001
        "40–60%",  # noqa: RUF001
        "60–80%",  # noqa: RUF001
        "80% and over",
    ]
    # offshore kinds draw on the offshore regions
    sea = _layer(demo_run, layer="land_availability", tech="offwind", window=WIDE)
    assert sea.option["visualMap"]["colorKey"]["value"] == "ramp:offwind"
    # a run without the eligibility grid falls back to the cells and says so
    (demo_run / "resources" / "demo" / "availability_grid_onwind.nc").rename(
        demo_run / "resources" / "demo" / "availability_grid_onwind.nc.away"
    )
    try:
        fallback = _layer(demo_run, layer="land_availability", window=SH)
    finally:
        (demo_run / "resources" / "demo" / "availability_grid_onwind.nc.away").rename(
            demo_run / "resources" / "demo" / "availability_grid_onwind.nc"
        )
    assert any(s.get("customKind") == "cells" for s in fallback.option["series"])
    assert any("save_availability_grid" in n for n in fallback.notes)


def test_power_plants_are_legend_groups_of_sized_dots(demo_run: Path) -> None:
    spec = _layer(demo_run, layer="power_plants", window=SH)
    option = spec.option
    groups = [
        s
        for s in option["series"]
        if s.get("colorKey", {}).get("dimension") == "plant_kind"
    ]
    names = [g["name"] for g in groups]
    assert names[:3] == ["solar", "offwind", "onwind"]
    assert option["legend"]["data"] == names
    assert "visualMap" not in option
    solar = groups[0]
    assert solar["symbol"] == "rect"
    assert solar["type"] == "scatter"
    nuclear = next(g for g in groups if g["name"] == "nuclear")
    assert nuclear["data"][0]["name"] == "Brokdorf: Nuclear, 1,410 MW, 1986"
    assert nuclear["data"][0]["symbolSize"] > solar["data"][0]["symbolSize"]
    assert nuclear["itemStyle"] == {"opacity": 0.9, "borderWidth": 0.8}
    assert nuclear["tooltip"] == {"formatter": "{b}"}
    # the plants draw over everything, the towns (z 5) included
    assert all(g["z"] == 6 for g in groups)
    assert spec.carriers["PHS"].nice_name == "Pumped hydro"
    assert spec.carriers["other"].color == "#8e7cc3"
    assert any("summed per 2 km" in n for n in spec.notes)
    continent = _layer(demo_run, layer="power_plants", window=WIDE)
    kinds = {s["name"] for s in continent.option["series"] if "colorKey" in s}
    assert "onwind" not in kinds
    assert "solar" not in kinds
    assert any("left out at this scale" in n for n in continent.notes)


def test_the_grid_strokes_by_voltage_with_substations_at_region_scale(
    demo_run: Path,
) -> None:
    spec = _layer(demo_run, layer="grid", window=SH, regions=True)
    option = spec.option
    roles = [
        s["mapRole"]
        for s in option["series"]
        if s.get("type") == "lines" and "mapRole" in s
    ]
    for role in ("ac220", "ac380", "dc"):
        assert (
            roles.index(f"{role}Casing") == roles.index(role) - 1
        )  # the casing just under
    stroke = next(s for s in option["series"] if s.get("mapRole") == "ac380")
    casing = next(s for s in option["series"] if s.get("mapRole") == "ac380Casing")
    assert stroke["z"] == 3
    assert stroke["polyline"] is True
    widths = [d["lineStyle"]["width"] for d in stroke["data"]]
    casings = [d["lineStyle"]["width"] for d in casing["data"]]
    assert all(
        c == pytest.approx(w + 1.4) for w, c in zip(widths, casings, strict=True)
    )
    assert all("kV line" in d["name"] for d in stroke["data"])
    assert casing["silent"] is True
    assert "tooltip" in stroke
    dc = next(s for s in option["series"] if s.get("mapRole") == "dc")
    assert dc["lineStyle"]["type"] == [5, 3]
    substations = [
        s
        for s in option["series"]
        if s.get("colorKey", {}).get("dimension") == "model_bus"
    ]
    assert [s["name"] for s in substations] == ["DE0 0AC", "DE0 8AC", "substation"]
    assert all(s["z"] == 4 for s in substations)
    assert option["legend"]["data"] == ["DE0 0AC", "DE0 8AC", "substation"]
    assert spec.carriers["DE0 0AC"].nice_name == "Substations folding into DE0 0AC"
    # each model bus its own colour, the unnamed substations grey
    colours = [spec.carriers[k].color for k in ("DE0 0AC", "DE0 8AC", "substation")]
    assert len(set(colours)) == 3
    assert [g["map"] for g in option["geo"]] == ["land", "regions"]
    assert option["geo"][1]["borderRole"] == "stateBorder"  # edged like the borders
    assert any("fold into 2 model buses" in n for n in spec.notes)
    continent = _layer(demo_run, layer="grid", window=WIDE)
    assert not any("colorKey" in s for s in continent.option["series"])
    assert "legend" not in continent.option
    thin = next(s for s in continent.option["series"] if s.get("mapRole") == "ac380")
    assert max(d["lineStyle"]["width"] for d in thin["data"]) < max(widths)
    on_grid = _layer(demo_run, layer="plants_on_grid", window=SH)
    kinds = [s["name"] for s in on_grid.option["series"] if "colorKey" in s]
    assert kinds.index("nuclear") > kinds.index(
        "DE0 0AC"
    )  # plants over the substations
    assert on_grid.data is not None
    assert on_grid.data.columns == [
        "kind",
        "count",
        "capacity",
    ]


def _choropleth(spec: ChartSpec) -> dict[str, Any]:
    (entry,) = [
        s
        for s in spec.option["series"]
        if str(s.get("map", "")).startswith("choropleth:")
    ]
    return cast("dict[str, Any]", entry)


def test_capacity_factor_by_region_fills_the_model_regions_under_five_bands(
    demo_run: Path,
) -> None:
    spec = _layer(demo_run, layer="capacity_factor", by="region", window=SH)
    option = spec.option
    series = _choropleth(spec)
    assert series["type"] == "map"
    assert series["z"] == 3
    assert series["regionEdge"] == "surface"
    assert series["itemStyle"]["borderWidth"] == pytest.approx(1.0)  # region scale
    assert series["emphasis"]["disabled"] is False
    items = {d["name"]: d for d in series["data"]}
    assert set(items) == {"DE0 0AC", "DE0 7AC", "DE0 8AC"}
    assert items["DE0 0AC"]["value"] == pytest.approx(30.0)
    assert items["DE0 7AC"]["value"] == pytest.approx(22.5)
    assert items["DE0 8AC"]["value"] == -1  # not in the model: the missing band
    assert items["DE0 7AC"]["tooltip"]["formatter"] == (
        "Germany (DE0 7AC): 22.5% capacity factor, 4.0 GW could be built"
    )
    assert "not in the model" in items["DE0 8AC"]["tooltip"]["formatter"]
    assert option["tooltip"]["confine"] is True  # the hover card stays in the column
    assert "label" not in items["DE0 8AC"]
    assert items["DE0 0AC"]["label"] == {"show": True, "formatter": "30"}
    features = spec.maps[series["map"]]["features"]
    assert [f["properties"]["name"] for f in features] == list(items)
    (west, north), (east, south) = option["geo"][0]["boundingCoords"]
    for feature in features:
        lon, lat = feature["properties"]["cp"]
        assert west <= lon <= east
        assert south <= lat <= north
    # the choropleth is the regions: no ground borders, a banded key
    assert all(g["map"] != "regions" for g in option["geo"])
    visual = option["visualMap"]
    assert visual["type"] == "piecewise"
    assert "dimension" not in visual
    assert visual["seriesIndex"] == [option["series"].index(series)]
    assert visual["colorKey"]["value"] == "ramp:onwind"
    pieces = visual["pieces"]
    assert pieces[0] == {"lt": 0, "label": "Not in the model", "mapRole": "excluded"}
    assert pieces[1]["label"].startswith("under ")
    assert pieces[1]["gte"] == 0
    assert len(pieces) == 6
    assert "legend" not in option
    # the state borders run under the fills, the country borders over them
    z = {s["name"]: s["z"] for s in option["series"] if s.get("mapRole")}
    assert z.get("stateBorder", 2) == 2
    assert z.get("countryBorder", 4) == 4
    assert spec.data is not None
    assert spec.data.columns == ["region", "country", "capacity_factor", "potential_gw"]
    assert ["DE0 8AC", "DE", None, None] in spec.data.rows
    assert any("not in the model" in n for n in spec.notes)
    assert (
        default_title(
            parse_definition(
                "resource_map", None, {"layer": "capacity_factor", "by": "region"}, []
            )
        )
        == "Capacity factor by region, onshore wind"
    )
    # thinner seams at the continent; on a world-wide frame the regions are a
    # few px across, with no room for their values
    wide = _layer(demo_run, layer="capacity_factor", by="region", window=WIDE)
    assert _choropleth(wide)["itemStyle"]["borderWidth"] < 1.0
    world = ResourceMapQuery(
        layer="capacity_factor",
        by="region",
        run="demo",
        window={"bbox": [-170.0, -60.0, 170.0, 80.0]},
    )
    bare = SOURCE.render("map", world, demo_run, tiles=None)
    assert not any("label" in d for d in _choropleth(bare)["data"])


def test_potential_fills_the_offshore_regions_in_gigawatts(demo_run: Path) -> None:
    spec = _layer(demo_run, layer="potential", tech="offwind", window=SH)
    series = _choropleth(spec)
    items = {d["name"]: d for d in series["data"]}
    assert items["DE0 0AC"]["value"] == pytest.approx(2.0)
    assert items["DE0 7AC"]["value"] == pytest.approx(0.8)
    tip = items["DE0 0AC"]["tooltip"]["formatter"]
    assert tip.startswith("Germany (DE0 0AC): 2.0 GW could be built, ")
    assert "MW per km² of its sea, 50 km from shore" in tip
    visual = spec.option["visualMap"]
    assert visual["colorKey"]["value"] == "ramp:offwind"
    assert visual["pieces"][-1]["label"].endswith(" GW and over")
    assert visual["text"][1] == "Potential"
    assert spec.option["series"][0] is not series  # the context draws beneath
    assert (
        default_title(
            parse_definition("resource_map", None, {"layer": "potential"}, [])
        )
        == "Potential by region, onshore wind"
    )
    with pytest.raises(ChartRenderError, match="by=region applies to capacity_factor"):
        _layer(demo_run, layer="grid", by="region", window=SH)


def test_the_new_layers_cache_on_their_optional_files_too(demo_run: Path) -> None:
    definition = parse_definition(
        "resource_map", None, {"layer": "grid", "run": "demo", "window": SH}, []
    )
    files = input_files(definition, demo_run)
    assert {p.name for p in files} >= {"base.nc", "busmap_cluster_network.csv"}
    before = cache_key({}, files, [file_version(p) for p in files])
    busmap = demo_run / "resources" / "demo" / "busmap_cluster_network.csv"
    busmap.write_text(busmap.read_text() + "x,DE0 9AC\n")
    after = cache_key({}, files, [file_version(p) for p in files])
    assert before != after
    assert default_title(definition) == "The grid the model starts from"
    assert "tech" not in chart_directive(definition)
    with pytest.raises(ChartRenderError, match="tech"):
        parse_definition("resource_map", None, {"layer": "grid", "tech": "gas"}, [])
