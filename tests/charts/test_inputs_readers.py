"""The readers behind the weather-cell, plant and grid maps, on the synthetic run."""

from __future__ import annotations

import base64
import io
from itertools import pairwise
from typing import TYPE_CHECKING

import numpy as np
import pytest
from PIL import Image

from pypsa_app.backend.services.charts.compilers.polygons import Window
from pypsa_app.backend.services.charts.inputs import cells, plants
from pypsa_app.backend.services.charts.inputs.files import layer_files, techs_of
from pypsa_app.backend.services.charts.inputs.grid import grid
from pypsa_app.backend.services.charts.inputs.profiles import region_values
from pypsa_app.backend.services.charts.inputs.raster import availability_image
from pypsa_app.backend.services.charts.inputs.shapes import (
    model_regions,
    region_areas,
    region_title,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from tests.helpers import rundata

if TYPE_CHECKING:
    from pathlib import Path

SH = Window(7.5, 53.2, 11.6, 55.3)
WIDE = Window(-2.0, 47.0, 18.0, 58.0)


def _regions(demo_run: Path, name: str = "onshore_regions") -> object:
    import geopandas as gpd

    return gpd.read_file(
        demo_run / "resources" / "demo" / f"{name}.geojson"
    ).geometry.to_numpy()


def test_files_resolve_per_layer_with_optional_extras(
    demo_run: Path, tmp_path: Path
) -> None:
    cf = layer_files(demo_run, "demo", "capacity_factor", "onwind")
    assert cf.data.name == "capacity_factor_onwind.nc"
    assert set(cf.extra) == {"availability:onwind"}
    land = layer_files(demo_run, "demo", "land_availability", "onwind")
    assert land.data.name == "availability_matrix_onwind.nc"
    assert set(land.extra) == {"eligibility:onwind"}
    # offwind stands for the three offshore kinds; the fixture has the AC one
    off = layer_files(demo_run, "demo", "land_availability", "offwind")
    assert off.data.name == "availability_matrix_offwind-ac.nc"
    assert off.extra == {}
    assert techs_of("offwind") == ("offwind-ac", "offwind-dc", "offwind-float")
    on_grid = layer_files(demo_run, "demo", "plants_on_grid")
    assert on_grid.data.name == "base.nc"
    assert set(on_grid.extra) == {"busmap_simplify", "busmap_cluster", "plants"}
    assert len(on_grid.all()) == 8
    with pytest.raises(ChartRenderError, match=r"capacity_factor_solar-hsat\.nc"):
        layer_files(demo_run, "demo", "capacity_factor", "solar-hsat")
    # a shared-base run keeps the files in resources/ itself
    shared = tmp_path / "shared"
    rundata.write_demo_run(shared)
    for path in list((shared / "resources" / "demo").iterdir()):
        path.rename(shared / "resources" / path.name)
    found = layer_files(shared, "other-run", "power_plants")
    assert found.data == shared / "resources" / "powerplants.csv"
    # by region: the profiles, the further offshore kinds where present
    by_region = layer_files(demo_run, "demo", "capacity_factor", "onwind", by="region")
    assert by_region.data.name == "profile_onwind.nc"
    assert by_region.extra == {}
    potential = layer_files(demo_run, "demo", "potential", "offwind")
    assert potential.data.name == "profile_offwind-ac.nc"
    assert set(potential.extra) == {"profile:offwind-dc"}


def test_capacity_cells_carry_the_open_share_and_stop_at_the_regions(
    demo_run: Path,
) -> None:
    files = layer_files(demo_run, "demo", "capacity_factor", "onwind")
    drawn = cells.capacity_cells(files, "onwind", SH, _regions(demo_run))
    assert drawn.size == pytest.approx(0.3)
    lons = {lon for lon, *_ in drawn.items}
    assert min(lons) >= SH.west - 0.3
    assert max(lons) <= SH.east + 0.3
    values = {lon: v for lon, _, v, _ in drawn.items}
    assert values[min(lons)] < values[max(lons)]  # rises from west to east
    opens = {lon: o for lon, _, _, o in drawn.items}
    assert opens[8.55] == pytest.approx(0.3)  # the west half, opened by a third
    assert opens[10.05] == 0.0  # the shut column
    assert opens[10.35] == pytest.approx(1.0)
    # nothing over the sea beyond the run's regions
    assert all(lat <= 55.35 for _, lat, _, _ in drawn.items)
    # the window frames the whole continent: cells only where the run has land
    # or any open share, never across the rest of the frame
    wide = cells.capacity_cells(files, "onwind", WIDE, _regions(demo_run))
    assert len(drawn.items) <= len(wide.items) <= len(rundata.XS) * len(rundata.YS)
    assert all(
        7.0 <= lon <= 12.0 and 53.0 <= lat <= 55.4 for lon, lat, _, _ in wide.items
    )


def test_availability_cells_sum_the_offshore_kinds_and_clip_to_the_regions(
    demo_run: Path,
) -> None:
    files = layer_files(demo_run, "demo", "land_availability", "onwind")
    drawn = cells.availability_cells(files, "onwind", SH, _regions(demo_run))
    shares = {(lon, lat): v for lon, lat, v, _ in drawn.items}
    assert all(0.0 <= v <= 100.0 for v in shares.values())
    assert shares[(10.05, 54.25)] == 0.0
    assert shares[(10.35, 54.25)] == 100.0
    off = layer_files(demo_run, "demo", "land_availability", "offwind")
    sea = cells.availability_cells(
        off, "offwind", SH, _regions(demo_run, "offshore_regions")
    )
    assert sea.items
    assert cells.offshore("offwind-dc")
    assert not cells.offshore("solar")


def test_the_raw_lists_bioenergy_fuels_are_biomass() -> None:
    assert plants.plant_kind("Solid Biomass", "Steam Turbine") == "biomass"
    assert plants.plant_kind("Biogas", "Combustion Engine") == "biomass"
    assert plants.plant_kind("Bioenergy", "Steam Turbine") == "biomass"
    assert plants.plant_kind("Heat Storage", "") == "other"


def test_bands_take_five_equal_round_steps_fitted_to_the_values() -> None:
    assert cells.bands([20.0, 25.0, 30.0, 40.0, 53.0]) == [20.0, 25.0, 30.0, 35.0]
    assert len(cells.bands([7.0, 7.0, 7.0])) == 4  # a flat field still has bands
    assert cells.bands([]) == [1.0, 2.0, 3.0, 4.0]
    # a skewed field (Iberian solar: a tail down to 12%, most cells 16-19%)
    # gets its bands where its cells are, not one colour for most of them
    rng = np.random.default_rng(0)
    skewed = [*rng.uniform(12.0, 16.0, 120), *rng.uniform(16.0, 19.4, 580)]
    edges = cells.bands(skewed)
    steps = {round(b - a, 6) for a, b in pairwise(edges)}
    assert len(steps) == 1  # equal bands
    held = np.histogram(skewed, [-np.inf, *edges, np.inf])[0]
    assert max(held) < 0.4 * len(skewed)
    assert all(round(e * 10) == e * 10 for e in edges)  # one decimal at most


def test_the_eligibility_image_pins_to_the_window_and_paints_open_and_natura(
    demo_run: Path,
) -> None:
    files = layer_files(demo_run, "demo", "land_availability", "onwind")
    image = availability_image(files.extra["eligibility:onwind"], SH)
    assert image.west == SH.west
    assert image.north == SH.north
    assert image.east >= SH.east
    assert image.south <= SH.south
    assert 0 < image.open_share < 1
    assert 0 < image.natura_share < 1
    assert image.light.startswith("data:image/png;base64,")
    png = Image.open(io.BytesIO(base64.b64decode(image.light.split(",", 1)[1])))
    assert png.size == (image.columns, image.rows)
    pixels = np.asarray(png.convert("RGBA"))
    opaque = pixels[..., 3] > 0
    assert 0 < opaque.mean() < 1  # open and hatched cells over a transparent rest
    colours = {tuple(c) for c in pixels[opaque][:, :3].tolist()}
    assert (0x7F, 0xA0, 0xD6) in colours  # the light theme's open token
    assert (0x2E, 0x6E, 0x40) in colours  # the Natura stripes
    assert image.dark != image.light


def test_plants_group_by_kind_and_cut_by_scale(demo_run: Path) -> None:
    files = layer_files(demo_run, "demo", "power_plants")
    region = plants.plants(files.data, SH, 9)
    kinds = [g.kind for g in region]
    assert kinds[:3] == ["solar", "offwind", "onwind"]  # the summed cells first
    assert "geothermal" not in kinds  # 5 MW: under the region's 10 MW floor
    assert "lignite" not in kinds  # outside the window
    onwind = next(g for g in region if g.kind == "onwind")
    assert len(onwind.points) == 1  # two turbines a kilometre apart share a 2 km cell
    assert onwind.points[0].tip == "Onshore wind, 6.0 MW in 2 turbines within 2 km"
    assert onwind.capacity_mw == 6.0
    solar = next(g for g in region if g.kind == "solar")
    assert solar.square  # the rooftop counts at region scale
    assert len(solar.points) == 2
    nuclear = next(g for g in region if g.kind == "nuclear")
    assert nuclear.points[0].tip == "Brokdorf: Nuclear, 1,410 MW, 1986"
    assert nuclear.points[0].size == pytest.approx(
        2 * (2.2 + 0.55 * 1410**0.5), abs=0.05
    )
    assert kinds[-1] == "nuclear"  # the largest fleet draws on top
    continent = plants.plants(files.data, SH, 5)
    assert {g.kind for g in continent} == {"gas", "coal", "PHS", "battery", "nuclear"}
    assert next(g for g in continent if g.kind == "battery").points[
        0
    ].size == pytest.approx(2 * 0.15 * 10, abs=0.05)
    assert plants.min_mw(5) == 100.0
    assert plants.min_mw(7) == 50.0
    assert plants.min_mw(9) == 10.0
    assert plants.cell_km(5) is None
    assert plants.cell_km(9) == 2.0
    # a window framing countries at continent scale sums them on a coarse cell,
    # each cell of 50 MW or more: the offshore farm, not the two turbines
    framed = plants.survey(files.data, SH, 5, framed=True).groups
    assert plants.cell_km(5, framed=True) == 30.0
    offwind = next(g for g in framed if g.kind == "offwind")
    assert offwind.points[0].tip == "Offshore wind, 288 MW in 1 turbines within 30 km"
    assert next(g for g in framed if g.kind == "onwind").points == []
    assert plants.plant_kind("Hydro", "Reservoir") == "hydro"
    assert plants.plant_kind("Hydro", "Pumped Storage") == "PHS"
    assert plants.plant_kind("Wind", "Offshore") == "offwind"
    assert plants.plant_kind("Hydrogen Storage", "") == "other"
    with pytest.raises(ChartRenderError, match="no plant"):
        plants.plants(files.data, Window(0.0, 40.0, 1.0, 41.0), 9)


def test_the_grid_reads_the_base_network_with_widths_and_folds_substations(
    demo_run: Path,
) -> None:
    files = layer_files(demo_run, "demo", "grid")
    groups, substations, n_buses = grid(files, SH, 9)
    assert n_buses == 6
    by_role = {g.role: g for g in groups}
    assert set(by_role) == {"ac220", "ac380", "dc"}
    assert by_role["ac220"].circuits == 1
    assert by_role["ac380"].circuits == 4
    widths = {line.tip: line.width for line in by_role["ac380"].lines}
    assert widths["380 kV line, 1,698 MVA, 55 km"] == pytest.approx(2.2)
    assert widths["380 kV line, 6,792 MVA, 105 km"] == pytest.approx(5.2)
    # the line without a geometry runs straight between its buses
    straight = next(line for line in by_role["ac380"].lines if "105 km" in line.tip)
    assert straight.coords == [[9.3, 53.7], [10.9, 53.7]]
    assert by_role["dc"].dashed
    assert by_role["dc"].circuits == 1  # the converter stub is skipped
    assert by_role["dc"].lines[0].tip.startswith("DC link, 1,400 MW")
    assert substations is not None
    assert {bus: len(v) for bus, v in substations.by_bus.items()} == {
        "DE0 0AC": 4,
        "DE0 8AC": 1,
        "": 1,
    }
    assert (
        substations.by_bus["DE0 8AC"][0][2] == "Substation, 380 kV, folds into DE0 8AC"
    )
    # the continent: thinner lines, no substations
    wide, none, _ = grid(files, WIDE, 5)
    assert none is None
    assert {g.role: g.lines[0].width for g in wide}["dc"] == pytest.approx(0.9)
    # without busmaps every substation is unnamed
    bare = layer_files(demo_run, "demo", "grid")
    bare.extra.clear()
    _, unnamed, _ = grid(bare, SH, 9)
    assert unnamed is not None
    assert set(unnamed.by_bus) == {""}


def test_region_values_fold_the_classes_and_the_offshore_kinds(demo_run: Path) -> None:
    folder = demo_run / "resources" / "demo"
    onwind, years = region_values([folder / "profile_onwind.nc"])
    assert years == 1
    assert list(onwind.index) == ["DE0 0AC", "DE0 7AC"]  # DE0 8AC is left out
    assert onwind.loc["DE0 0AC", "cf"] == pytest.approx(30.0)
    # two resource classes: potential summed, the mean weighted by it
    assert onwind.loc["DE0 7AC", "potential_mw"] == pytest.approx(4000.0)
    assert onwind.loc["DE0 7AC", "cf"] == pytest.approx(22.5)
    offshore, _ = region_values(
        [folder / "profile_offwind-ac.nc", folder / "profile_offwind-dc.nc"]
    )
    assert offshore.loc["DE0 0AC", "potential_mw"] == pytest.approx(2000.0)
    assert offshore.loc["DE0 0AC", "cf"] == pytest.approx(52.5)
    assert offshore.loc["DE0 0AC", "distance_km"] == pytest.approx(50.0)
    assert offshore.loc["DE0 7AC", "cf"] == pytest.approx(50.0)
    with pytest.raises(ChartRenderError, match="not a renewable profile"):
        region_values([folder / "availability_matrix_onwind.nc"])


def test_model_regions_fit_the_window_and_name_their_country(demo_run: Path) -> None:
    path = demo_run / "resources" / "demo" / "onshore_regions.geojson"
    every = model_regions(path, WIDE)
    assert set(every) == {"DE0 0AC", "DE0 7AC", "DE0 8AC"}
    corner = model_regions(path, Window(7.5, 53.2, 8.5, 53.8))
    assert 0 < len(corner) < 3
    for geometry in corner.values():
        west, _, _, north = geometry.bounds
        assert west >= 7.5 - 1e-6
        assert north <= 53.8 + 1e-6
    areas = region_areas(path)
    assert all(a > 1000 for a in areas.values())  # km², whole regions
    assert region_title("DE0 7AC") == "Germany (DE0 7AC)"
    assert region_title("ZZ1 0") == "ZZ1 0"


def test_quantile_bands_spread_skewed_values_and_fall_back_when_flat() -> None:
    skewed = [1.0, 2.0, 3.0, 5.0, 8.0, 13.0, 21.0, 34.0, 55.0, 89.0]
    edges = cells.quantile_bands(skewed)
    assert len(edges) == 4
    assert edges == sorted(edges)
    held = [
        sum(1 for v in skewed if low <= v < high)
        for low, high in zip([0.0, *edges], [*edges, 1e9], strict=True)
    ]
    assert max(held) <= 3  # no band holds most regions
    assert cells.quantile_bands([5.0] * 10) == cells.bands([5.0] * 10)
    assert cells.quantile_bands([1.0, 2.0]) == cells.bands([1.0, 2.0])


def test_the_readers_hold_up_under_parallel_renders(demo_run: Path) -> None:
    """The api renders a report's maps in parallel threads; HDF5 is not
    thread-safe, so the readers take turns (a race failed with HDF errors
    and could take the process down)."""
    from concurrent.futures import ThreadPoolExecutor

    folder = demo_run / "resources" / "demo"
    files = layer_files(demo_run, "demo", "capacity_factor", "onwind")
    regions = _regions(demo_run)

    def read(i: int) -> tuple[int, float]:
        if i % 2:
            drawn = cells.capacity_cells(files, "onwind", SH, regions)
            return len(drawn.items), 0.0
        values, _ = region_values([folder / "profile_onwind.nc"])
        return len(values), float(values["cf"].sum())

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(read, range(32)))
    assert len({r for i, r in enumerate(results) if i % 2}) == 1
    assert len({r for i, r in enumerate(results) if not i % 2}) == 1
