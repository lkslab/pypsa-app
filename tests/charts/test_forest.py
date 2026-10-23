"""The bundled forest mask the map context draws below zoom 7."""

from __future__ import annotations

import shapely

from pypsa_app.backend.services.charts.compilers.polygons import Window
from pypsa_app.backend.services.charts.inputs.forest import forest
from pypsa_app.backend.services.charts.inputs.osm import context_for
from tests.charts.test_osm import EUROPE
from tests.helpers.tiles import SyntheticTileStore

SCANDINAVIA = Window(10.0, 58.0, 20.0, 64.0)


def test_a_wooded_window_has_forest_inside_it() -> None:
    wood = forest(SCANDINAVIA)
    assert wood is not None
    box = shapely.box(10.0, 58.0, 20.0, 64.0)
    assert wood.difference(box).area < 1e-9
    # Sweden and Norway are largely wooded at this cut
    assert wood.area > 0.2 * box.area


def test_the_open_sea_has_none() -> None:
    # mid-Atlantic, clear of the Azores (which are wooded)
    assert forest(Window(-45.0, 20.0, -35.0, 28.0)) is None


def test_the_rows_of_cells_merge_into_patches() -> None:
    wood = forest(SCANDINAVIA)
    assert wood is not None
    # one part per row of cells would mean the rows never met
    rows = (64.0 - 58.0) * 24
    assert len(shapely.get_parts(wood)) < rows


def test_a_continent_draws_the_bundled_forest() -> None:
    context = context_for(EUROPE, SyntheticTileStore())
    assert context is not None
    assert context.zoom == 5
    assert "forest" in context.areas
