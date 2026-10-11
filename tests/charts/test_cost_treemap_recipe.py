"""The cost treemap recipe: system cost by bus carrier, then carrier."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.recipes import cost_treemap
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str) -> dict[str, Any]:
    f = store.get(fixture)
    return render_recipe("cost_treemap", {}, f.records, f.networks).model_dump()


def leaves(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        leaf
        for series in spec["option"]["series"]
        for group in series["data"]
        for leaf in group["children"]
    ]


def test_registered_before_the_map_recipes_with_one_network() -> None:
    names = list(RECIPES)
    assert names.index("sankey") < names.index("cost_treemap")
    assert names.index("cost_treemap") < names.index("capacity_map")
    assert RECIPES["cost_treemap"].max_networks == 1
    assert RECIPES["cost_treemap"].lint is False


@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "storage_hvdc"])
def test_leaf_sum_equals_system_cost(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    f = stats_fixtures.get(fixture)
    total = float(
        compute_statistics(
            StatisticsQuery(metric="system_cost", networks=f.networks, groupby=False),
            f.records,
        )
        .frame["value"]
        .sum()
    )
    spec = render(stats_fixtures, fixture)
    drawn = sum(leaf["value"] for leaf in leaves(spec))
    assert drawn == pytest.approx(total, rel=1e-9)
    assert spec["unit"] == "currency"


def test_two_levels_with_color_keys(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    (series,) = spec["option"]["series"]
    assert series["type"] == "treemap"
    for group in series["data"]:
        assert group["colorKey"] == {"dimension": "bus_carrier", "value": group["name"]}
        for leaf in group["children"]:
            assert leaf["colorKey"] == {"dimension": "carrier", "value": leaf["name"]}


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(ChartRenderError, match="at most 1"):
        render_recipe("cost_treemap", {}, f.records, f.networks)


def test_params_are_empty() -> None:
    with pytest.raises(ChartRenderError):
        render_recipe("cost_treemap", {"x": 1}, [], ["n"])


def test_revenues_panel_and_net_total_note(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "bus_carrier": ["AC", "AC", "gas", "unassigned"],
            "carrier": ["wind", "load shedding", "gas", "export"],
            "value": [10.0, 6.0, 4.0, -7.5],
        }
    )
    monkeypatch.setattr(cost_treemap, "pair_frame", lambda *_a, **_k: (frame, "EUR"))
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render_recipe("cost_treemap", {}, f.records, f.networks).model_dump()
    costs, revenues = spec["option"]["series"]
    assert (costs["name"], revenues["name"]) == ("System cost", "Revenues")

    def total(series: dict[str, Any]) -> float:
        return sum(c["value"] for g in series["data"] for c in g["children"])

    net = float(frame["value"].sum())
    assert total(costs) - total(revenues) == pytest.approx(net, abs=1e-12)
    assert any("net system cost 12.5 EUR" in n for n in spec["notes"])


def test_no_note_without_revenues(stats_fixtures: FixtureStore) -> None:
    assert render(stats_fixtures, "storage_hvdc")["notes"] == []


def test_several_periods_or_scenarios_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="several periods"):
        render(stats_fixtures, "multi_period")
    with pytest.raises(ChartRenderError, match="several scenarios"):
        render(stats_fixtures, "stochastic_network")
