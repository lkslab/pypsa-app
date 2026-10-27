"""The map context: tiles to roles, at the window's scale, without a server."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import shapely

from pypsa_app.backend.services.charts.compilers.polygons import (
    AREA_ROLES,
    LINE_ROLES,
    Window,
)
from pypsa_app.backend.services.charts.inputs.forest import CREDIT as FOREST_CREDIT
from pypsa_app.backend.services.charts.inputs.osm import (
    CREDIT,
    DiskTileStore,
    MemoryTileStore,
    context_for,
    default_store,
    tile_cache_dir,
    tiles_for,
    zoom_for,
)
from tests.helpers.settings import settings_override
from tests.helpers.tiles import SyntheticTileStore, synthetic_tile

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SH = Window(7.3, 53.1, 11.8, 55.4)
EUROPE = Window(-12.0, 34.0, 32.0, 72.0)


def _points(coordinates: Any) -> Iterator[tuple[float, float]]:
    """Every lon/lat pair of a nested GeoJSON coordinate array."""
    if coordinates and isinstance(coordinates[0], (int, float)):
        yield coordinates[0], coordinates[1]
        return
    for part in coordinates:
        yield from _points(part)


def test_the_zoom_follows_the_window_scale_and_caps_the_tile_count() -> None:
    assert zoom_for(SH) == 9
    assert zoom_for(Window(5.0, 47.0, 15.5, 55.5)) == 7  # a country
    assert zoom_for(EUROPE) == 5
    # a tall region would take hundreds of z9 tiles: it steps out
    assert zoom_for(Window(5.0, 36.0, 10.9, 60.0)) < 9
    assert len(tiles_for(SH, 9)) == 49
    assert tiles_for(Window(0.0, 0.1, 0.1, 0.2), 1) == [(1, 0)]


def test_a_tile_lands_in_lon_lat_inside_the_window_and_roles_merge() -> None:
    store = SyntheticTileStore()
    context = context_for(SH, store)
    assert context is not None
    assert context.zoom == 9
    assert context.tiles == 49
    assert sorted(store.asked)[0] == (9, 266, 160)
    assert set(context.areas) == set(AREA_ROLES)
    for role, geometry in context.areas.items():
        assert geometry["type"] in {"Polygon", "MultiPolygon"}, role
        coords = json.dumps(geometry["coordinates"])
        assert "4096" not in coords  # converted off the tile grid
    for lon, lat in _points(context.areas["water"]["coordinates"]):
        assert SH.west - 1e-6 <= lon <= SH.east + 1e-6
        assert SH.south - 1e-6 <= lat <= SH.north + 1e-6
    assert set(context.lines) == set(LINE_ROLES)
    # the sea strip's inner edge, one line per column of tiles, never the window frame
    for line in context.lines["coast"]:
        assert all(abs(lon - SH.west) > 1e-3 for lon, _ in line)
    # the motorway runs through every tile of a row: merged into one line per
    # row, the window's full width (a row whose middle lies outside is clipped)
    rows = len({y for _, y in tiles_for(SH, 9)})
    motorways = context.lines["motorway"]
    assert rows - 2 <= len(motorways) <= rows
    assert all(line[0][0] == SH.west and line[-1][0] == SH.east for line in motorways)
    assert all(len(line) >= 2 for lines in context.lines.values() for line in lines)
    # the capital and the city; the town in rank sits too close to the capital
    # on a 110 px tile, the village and the low town are never asked
    assert [p.name for p in context.places] == ["Capital", "Port"]
    assert [p.tier for p in context.places] == [0, 1]
    wide = context_for(SH, store, pixels=2000)  # a wider card: the town clears it
    assert wide is not None
    assert [p.name for p in wide.places] == ["Capital", "Port", "Mill"]
    assert [p.tier for p in wide.places] == [0, 1, 3]


def test_the_continent_keeps_rivers_and_country_borders_and_names_no_town() -> None:
    context = context_for(EUROPE, SyntheticTileStore())
    assert context is not None
    assert context.zoom == 5
    assert set(context.lines) == {"river", "coast", "countryBorder"}
    assert context.places == []  # the continent names no town


def test_a_labelled_continent_names_its_capitals_and_cities() -> None:
    context = context_for(EUROPE, SyntheticTileStore(), labelled=True)
    assert context is not None
    assert context.zoom == 5
    # the same lines: only the names are added
    assert set(context.lines) == {"river", "coast", "countryBorder"}
    assert context.places
    assert {p.tier for p in context.places} <= {0, 1}
    # the bundled forest is drawn below zoom 7: the map credits it with the tiles
    assert context.credits == (CREDIT, FOREST_CREDIT)


def test_a_focused_continent_names_only_the_places_inside_its_focus() -> None:
    store = SyntheticTileStore()
    whole = shapely.box(EUROPE.west, EUROPE.south, EUROPE.east, EUROPE.north)
    everywhere = context_for(EUROPE, store, labelled=True)
    inside = context_for(EUROPE, store, labelled=True, within=whole)
    assert everywhere is not None
    assert inside is not None
    assert inside.places == everywhere.places
    nowhere = context_for(EUROPE, store, labelled=True, within=shapely.box(0, 0, 1, 1))
    assert nowhere is not None
    assert nowhere.places == []


def test_a_missing_tile_is_sea_and_an_unreachable_one_is_no_context() -> None:
    coords = [(9, x, y) for x, y in tiles_for(SH, 9)]
    store = SyntheticTileStore(missing=frozenset(coords[:10]))
    context = context_for(SH, store)
    assert context is not None
    assert context.tiles == len(coords) - 10
    assert context_for(SH, SyntheticTileStore(broken=frozenset(coords[5:6]))) is None
    assert context_for(SH, MemoryTileStore({})) is not None  # nothing anywhere: bare


def test_the_disk_store_keeps_tiles_and_misses_and_reports_a_dead_server(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["User-Agent"].startswith("pypsa-app")
        if request.url.path.endswith("/1.pbf"):
            return httpx.Response(404)
        if request.url.path.endswith("/2.pbf"):
            return httpx.Response(500)
        return httpx.Response(200, content=synthetic_tile())

    store = DiskTileStore(tmp_path, "https://tiles.test/build")
    store._client = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"User-Agent": "pypsa-app test"}
    )
    assert store.tile(9, 1, 0) == synthetic_tile()
    assert store.tile(9, 1, 0) == synthetic_tile()  # from disk
    assert store.tile(9, 1, 1) == b""
    assert store.tile(9, 1, 1) == b""
    assert store.tile(9, 1, 2) is None
    assert calls == ["/build/9/1/0.pbf", "/build/9/1/1.pbf", "/build/9/1/2.pbf"]
    assert (tmp_path / "9" / "1" / "0.pbf").stat().st_size == len(synthetic_tile())
    assert (tmp_path / "9" / "1" / "1.pbf").stat().st_size == 0

    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    store._client = httpx.Client(transport=httpx.MockTransport(dead))
    assert store.tile(9, 2, 2) is None
    assert not (tmp_path / "9" / "2").exists()


def test_the_app_store_follows_the_setting(tmp_path: Path) -> None:
    assert default_store() is None  # the suite runs without a tile server
    settings_override(
        osm_tiles_url="https://tiles.test/planet/2026_pt/", data_dir=str(tmp_path)
    )
    store = default_store()
    assert isinstance(store, DiskTileStore)
    assert tile_cache_dir("https://tiles.test/planet/2026_pt/") == (
        tmp_path.resolve() / "cache" / "osm-tiles" / "2026_pt"
    )
