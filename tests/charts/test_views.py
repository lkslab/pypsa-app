"""The duration-curve and heatmap views of the generic statistics."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.compilers.duration import duration
from pypsa_app.backend.services.charts.encoding import assign_encoding
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.query import (
    StatisticsFrame,
    StatisticsQuery,
)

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


def test_duration_multi_network_gives_per_network_series() -> None:
    # Any real statistic keeps one categorical column beside network and time,
    # which the encoding refuses, so the frame is synthetic.
    snapshots = pd.date_range("2025-01-01", periods=6, freq="h")
    frame = pd.DataFrame(
        {
            "network": ["a"] * 6 + ["b"] * 4,
            "snapshot": list(snapshots) + list(snapshots[:4]),
            "value": [3.0, 1, 2, 5, 4, 0, 7, 9, 8, 6],
        }
    )
    result = StatisticsFrame(frame=frame, unit="MW", dimensions=("network", "snapshot"))
    query = StatisticsQuery(
        metric="energy_balance", networks=["a", "b"], groupby_time="none"
    )
    data, enc = assign_encoding(result, query)
    assert (enc.x, enc.series) == ("snapshot", "network")
    series = duration(data, enc, "MW").option["series"]
    assert [s["name"] for s in series] == ["a", "b"]
    assert [s["colorKey"]["dimension"] for s in series] == ["network", "network"]
    # Different lengths land on the same grid, still descending.
    assert series[0]["data"][0] == [0, 5.0]
    assert series[1]["data"][0] == [0, 9.0]
    assert [x for x, _ in series[0]["data"]] == [x for x, _ in series[1]["data"]]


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
