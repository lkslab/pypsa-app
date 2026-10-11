"""The capacity map recipe: a pie per bus, sized by the engine's capacity."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.compilers.geo import BASEMAP, basemap
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.helpers.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_recipe("capacity_map", params, f.records, f.networks).model_dump()


def sited_record(tmp_path: Path, coordinates: dict[str, tuple[float, float]]) -> Path:
    n = sited_network()
    for bus, (x, y) in coordinates.items():
        n.buses.loc[bus, ["x", "y"]] = (x, y)
    record = tmp_path / str(uuid.uuid4())
    write_network_record(n, record)
    return record


def pies(spec: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        s["name"]: {d["name"]: d["value"] for d in s["data"]}
        for s in spec["option"]["series"]
    }


def test_registered_with_one_network() -> None:
    assert list(RECIPES)[-2:] == ["capacity_map", "conversion_graph"]
    assert RECIPES["capacity_map"].max_networks == 1
    assert RECIPES["capacity_map"].lint is False


@pytest.mark.parametrize("metric", ["optimal_capacity", "installed_capacity"])
@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "scigrid_de"])
def test_pie_sums_equal_engine_per_bus_capacity(
    stats_fixtures: FixtureStore, fixture: str, metric: str
) -> None:
    f = stats_fixtures.get(fixture)
    frame = compute_statistics(
        StatisticsQuery(metric=metric, networks=f.networks, groupby=["bus"]),
        f.records,
    ).frame
    expected = frame.groupby("bus")["value"].sum()
    spec = render(stats_fixtures, fixture, metric=metric)
    drawn = {bus: sum(p.values()) for bus, p in pies(spec).items()}
    positive = expected[expected > 0]
    assert set(drawn) <= set(positive.index)
    for bus, total in drawn.items():
        assert total == pytest.approx(positive[bus], rel=1e-9)
    assert spec["unit"]


def test_color_keys_and_basemap(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed")
    for series in spec["option"]["series"]:
        assert series["coordinateSystem"] == "geo"
        for item in series["data"]:
            assert item["colorKey"] == {"dimension": "carrier", "value": item["name"]}
    assert spec["option"]["geo"]["map"] == BASEMAP
    assert spec["maps"][BASEMAP] == basemap()
    assert spec["maps"][BASEMAP]["features"]


def test_carrier_param_filters_slices(stats_fixtures: FixtureStore) -> None:
    full = pies(render(stats_fixtures, "ac_dc_meshed"))
    carrier = next(iter(next(iter(full.values()))))
    only = pies(render(stats_fixtures, "ac_dc_meshed", carrier=[carrier]))
    assert only
    assert all(set(p) == {carrier} for p in only.values())


def test_buses_without_coordinates_are_noted(tmp_path: Path) -> None:
    record = sited_record(tmp_path, {"a0": (10.0, 50.0), "a1": (11.0, 51.0)})
    spec = render_recipe(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    drawn = pies(spec)
    assert set(drawn) == {"a0", "a1"}
    assert len(spec["notes"]) == 1
    assert "without coordinates" in spec["notes"][0]


def test_no_coordinates_at_all_is_refused(tmp_path: Path) -> None:
    record = sited_record(tmp_path, {})
    with pytest.raises(ChartRenderError, match="coordinates"):
        render_recipe("capacity_map", {"metric": "installed_capacity"}, [record], ["n"])


def test_unknown_param_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="metric"):
        render(stats_fixtures, "ac_dc_meshed", metric="nope")


def test_unplaced_buses_at_the_origin_are_not_drawn(
    stats_fixtures: FixtureStore,
) -> None:
    # storage_hvdc leaves every bus at pypsa's default 0, 0
    with pytest.raises(ChartRenderError, match="coordinates"):
        render(stats_fixtures, "storage_hvdc")
