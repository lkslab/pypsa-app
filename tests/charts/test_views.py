"""The duration-curve and heatmap views of the generic statistics."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore

NO_TIME = 'needs a time axis: set groupby_time="none" or a step'
BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
    "groupby_time": "none",
}


def render(
    store: FixtureStore, fixture: str, recipe: str, params: dict[str, Any]
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_recipe(recipe, params, f.records, f.networks).model_dump()


def test_registered() -> None:
    assert {"duration_curve", "heatmap"} <= set(RECIPES)
    assert "kind" not in RECIPES["heatmap"].params_model.model_fields


def test_duration_monotone_non_increasing_on_percent_grid(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    series = spec["option"]["series"]
    assert series
    for s in series:
        xs = [x for x, _ in s["data"]]
        ys = [y for _, y in s["data"]]
        assert xs[0] == 0
        assert xs[-1] == 100
        assert len(xs) <= 500
        assert all(a >= b for a, b in pairwise(ys))
        assert s["colorKey"] == {"dimension": "carrier", "value": s["name"]}
    assert len({tuple(x for x, _ in s["data"]) for s in series}) == 1


def test_duration_multi_network_gives_per_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    # network + snapshot + a retained single-valued bus_carrier: refused
    # before single-valued dimensions stopped counting against the slots.
    spec = render(
        stats_fixtures,
        "comparison",
        "duration_curve",
        {**BALANCE, "groupby": ["bus_carrier"]},
    )
    series = spec["option"]["series"]
    assert len(series) == 2
    assert [s["colorKey"]["dimension"] for s in series] == ["network", "network"]
    assert spec["encoding"] == {"x": "snapshot", "series": "network", "time": True}
    assert "bus_carrier: AC" in spec["notes"]
    for s in series:
        ys = [y for _, y in s["data"]]
        assert all(a >= b for a, b in pairwise(ys))


def test_heatmap_cell_count_is_steps_times_members(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        "heatmap",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
        },
    )
    option = spec["option"]
    steps = option["xAxis"]["data"]
    members = option["yAxis"]["data"]
    assert members
    assert len(option["series"][0]["data"]) == len(steps) * len(members)
    vm = option["visualMap"]
    assert vm["colorKey"]["dimension"] == "value"
    assert vm["colorKey"]["value"] == "diverging"
    assert vm["min"] == -vm["max"]


@pytest.mark.parametrize("recipe", ["duration_curve", "heatmap"])
def test_static_metric_refused(stats_fixtures: FixtureStore, recipe: str) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render(
            stats_fixtures,
            "ac_dc_meshed",
            recipe,
            {"metric": "installed_capacity", "groupby": ["carrier"]},
        )
    assert raised.value.detail == NO_TIME
