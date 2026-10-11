"""The duration-curve and heatmap views of the generic statistics."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError, Encoding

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
@pytest.mark.parametrize("extra", [{}, {"groupby_time": "none"}])
def test_static_metric_refused_up_front(
    stats_fixtures: FixtureStore, recipe: str, extra: dict[str, Any]
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render(
            stats_fixtures,
            "ac_dc_meshed",
            recipe,
            {"metric": "installed_capacity", "groupby": ["carrier"], **extra},
        )
    assert raised.value.detail == (
        "installed_capacity has no time axis; chart a time-resolved metric instead"
    )


@pytest.mark.parametrize("recipe", ["duration_curve", "heatmap"])
def test_time_axis_refusal_precedes_dimension_refusal(
    stats_fixtures: FixtureStore, recipe: str
) -> None:
    with pytest.raises(ChartRenderError) as raised:
        render(
            stats_fixtures,
            "comparison",
            recipe,
            {"metric": "energy_balance", "groupby": ["carrier"]},
        )
    assert raised.value.detail == NO_TIME


def test_heatmap_time_steps_sorted() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2030-01-02", "2030-01-01", "2030-01-02"]),
            "carrier": ["a", "a", "b"],
            "value": [1.0, 2.0, 3.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="snapshot", series="carrier", time=True), None)
    steps = drawn.option["xAxis"]["data"]
    assert steps == sorted(steps)
    assert len(steps) == 2


def test_heatmap_string_steps_keep_first_seen_order() -> None:
    frame = pd.DataFrame(
        {
            "step": ["t1", "t10", "t2", "t1"],
            "carrier": ["a", "a", "a", "b"],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="step", series="carrier", time=True), None)
    assert drawn.option["xAxis"]["data"] == ["t1", "t10", "t2"]
