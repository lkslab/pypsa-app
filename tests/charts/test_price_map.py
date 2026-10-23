"""The price map: regions drawn around the sites, filled by price."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import shapely

from pypsa_app.backend.services.charts.compilers.geo import world_countries
from pypsa_app.backend.services.charts.compilers.network_map import map_window
from pypsa_app.backend.services.charts.compilers.polygons import MapContext
from pypsa_app.backend.services.charts.compilers.price_map import (
    PricedSite,
    price_map,
    regions_window,
    site_regions,
)
from pypsa_app.backend.services.charts.sources.price_map import NO_PLACES, PERIODS
from pypsa_app.backend.services.charts.spec import ChartRenderError
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def _country(name: str) -> Any:
    return next(g for _iso, n, g in world_countries() if n == name)


def _window(sites: list[PricedSite]) -> Any:
    return map_window([(s.lon, s.lat) for s in sites])


def test_sites_in_one_country_share_it_out() -> None:
    sites = [PricedSite("west", 7.5, 50.5, 40.0), PricedSite("east", 12.5, 52.0, 60.0)]
    window = _window(sites)
    regions = site_regions(sites, window, None)
    germany = _country("Germany")
    assert set(regions) == {"west", "east"}
    for site in sites:
        region = regions[site.name]
        assert region.contains(shapely.Point(site.lon, site.lat))
        assert region.difference(germany).area < 1e-6
    whole = shapely.union_all(list(regions.values()))
    # the window crops the country; inside it the regions cover all of it
    seen = germany.intersection(
        shapely.box(window.west, window.south, window.east, window.north)
    )
    assert whole.area == pytest.approx(seen.area, rel=0.01)


def test_a_modelled_border_is_a_region_border() -> None:
    sites = [PricedSite("fr", 2.5, 47.0, 50.0), PricedSite("de", 7.0, 49.5, 70.0)]
    regions = site_regions(sites, _window(sites), None)
    france, germany = _country("France"), _country("Germany")
    # the German site is nearer to much of eastern France, yet France stays French
    assert regions["fr"].intersection(germany).area < 1e-6
    assert regions["de"].intersection(france).area < 1e-6


def test_a_site_off_every_outline_keeps_its_reach() -> None:
    # Singapore is too small for the 110m outlines; Johor is Malaysia
    sites = [
        PricedSite("sg", 103.82, 1.35, 90.0),
        PricedSite("johor", 103.5, 2.2, 60.0),
        PricedSite("kl", 101.7, 3.1, 50.0),
    ]
    regions = site_regions(sites, _window(sites), None)
    assert regions["sg"].contains(shapely.Point(103.82, 1.35))
    assert regions["sg"].area < 2.0


def test_the_sea_is_cut_from_every_region() -> None:
    sites = [PricedSite("a", 7.5, 50.5, 40.0), PricedSite("b", 12.5, 52.0, 60.0)]
    window = _window(sites)
    lake = shapely.box(9.0, 50.0, 11.0, 51.0)
    context = MapContext(
        zoom=5,
        tiles=1,
        areas={"water": shapely.geometry.mapping(lake)},
        lines={},
        places=[],
    )
    regions = site_regions(sites, window, context)
    for region in regions.values():
        assert region.intersection(lake).area < 1e-6


def test_the_map_bands_prices_and_prints_them() -> None:
    sites = [
        PricedSite("a", 7.5, 50.5, 62.41),
        PricedSite("b", 12.5, 52.0, 63.87),
        PricedSite("c", 9.5, 48.5, 63.1),
    ]
    drawn, maps, unshaped = price_map(
        sites, "EUR/MWh", window=_window(sites), context=None
    )
    assert unshaped == 0
    (choropleth,) = [s for s in drawn.option["series"] if s.get("name") == "price"]
    assert choropleth["map"] in maps
    labels = {
        d["name"]: d["label"]["formatter"] for d in choropleth["data"] if "label" in d
    }
    # a spread under 10 prints a decimal, so the regions read apart
    assert labels
    assert all("." in text for text in labels.values())
    visual = drawn.option["visualMap"]
    assert visual["colorKey"] == {"dimension": "value", "value": "ramp:price"}
    assert visual["text"][1] == "Price (EUR/MWh)"


def test_the_source_draws_a_solved_network_by_site(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render_spec("price_map", {}, f.records, f.networks, "price_map")
    assert spec.source == "price_map"
    assert spec.data is not None
    assert spec.data.columns == ["site", "lon", "lat", "price"]
    assert len(spec.data.rows) >= 2
    assert any("load-weighted" in note for note in spec.notes)


@pytest.mark.parametrize(
    ("fixture", "reason"),
    [("multi_period", PERIODS), ("model_energy", NO_PLACES)],
)
def test_the_source_refuses_what_has_no_map(
    stats_fixtures: FixtureStore, fixture: str, reason: str
) -> None:
    f = stats_fixtures.get(fixture)
    with pytest.raises(ChartRenderError, match=reason[:30]):
        render_spec("price_map", {}, f.records, f.networks, "price_map")


def test_the_window_fits_the_regions_not_the_sites() -> None:
    # two sites in southern Germany: the regions reach its northern coast
    sites = [
        PricedSite("a", 9.0, 48.5, 40.0),
        PricedSite("b", 12.0, 48.8, 60.0),
    ]
    window = regions_window(sites)
    germany = _country("Germany")
    west, south, east, north = germany.bounds
    assert window.north >= north
    assert window.south <= south
    assert window.west <= west
    assert window.east >= east


def test_overseas_parts_stay_off_the_map() -> None:
    # France's outline holds French Guiana; no site of the model is near it
    sites = [
        PricedSite("paris", 2.35, 48.85, 50.0),
        PricedSite("lyon", 4.8, 45.8, 55.0),
    ]
    window = regions_window(sites)
    assert window.west > -20


def test_a_map_credits_its_context() -> None:
    sites = [PricedSite("a", 7.5, 50.5, 40.0), PricedSite("b", 12.5, 52.0, 60.0)]
    context = MapContext(
        zoom=5, tiles=1, areas={}, lines={}, places=[], credits=("OSM", "forests")
    )
    drawn, _maps, _unshaped = price_map(
        sites, "EUR/MWh", window=_window(sites), context=context
    )
    (credit,) = drawn.option["graphic"]
    assert credit["role"] == "credit"
    assert credit["style"]["text"] == "OSM · forests"
    bare, _maps, _unshaped = price_map(
        sites, "EUR/MWh", window=_window(sites), context=None
    )
    assert "graphic" not in bare.option
