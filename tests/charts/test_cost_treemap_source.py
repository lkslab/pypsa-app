"""The cost treemap source: system cost by sector, then carrier."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.compilers.treemap import (
    FOLD_SHARE,
    LABEL_SHARE,
    treemap,
)
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.sources import cost_treemap
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("cost_treemap", {}, f.records, f.networks).model_dump()


def leaves(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        leaf
        for series in spec["option"]["series"]
        for item in series["data"]
        for leaf in item.get("children", [item])
    ]


def test_registered_with_one_network() -> None:
    assert FORMS["cost_treemap"]["cost_treemap"].max_networks == 1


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
    assert drawn == pytest.approx(total, rel=1e-5)
    assert spec["unit"] == "currency"


def test_carriers_inside_with_color_keys(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    (series,) = spec["option"]["series"]
    assert series["type"] == "treemap"
    for leaf in leaves(spec):
        assert leaf["colorKey"]["dimension"] in ("carrier", "sector")
        assert 0 < leaf["share"] <= 1
    assert spec["data"]["columns"] == ["sector", "carrier", "value"]


def frame_of(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["sector", "carrier", "value"])


def test_sectors_head_their_carriers_in_sector_order() -> None:
    frame = frame_of(
        [
            ("Heat", "heat pump", 30.0),
            ("Power", "wind", 50.0),
            ("Power", "solar", 20.0),
        ]
    )
    option = treemap(frame, "sector", "carrier", "EUR", order=["Power", "Heat"]).option
    [series] = option["series"]
    assert [g["name"] for g in series["data"]] == ["Power", "Heat"]
    assert series["data"][0]["colorKey"] == {"dimension": "sector", "value": "Power"}
    assert series["data"][0]["share"] == pytest.approx(0.7)
    # the root carries no header, the groups do, the leaves do not
    root, groups, members = series["levels"]
    assert root["upperLabel"]["show"] is False
    assert groups["upperLabel"]["show"] is True
    assert members["upperLabel"]["show"] is False


def test_one_sector_is_a_flat_treemap() -> None:
    frame = frame_of([("Power", "wind", 50.0), ("Power", "solar", 20.0)])
    [series] = treemap(frame, "sector", "carrier", "EUR").option["series"]
    assert [item["name"] for item in series["data"]] == ["wind", "solar"]
    assert all("children" not in item for item in series["data"])
    assert len(series["levels"]) == 2


def test_small_items_fold_into_other_and_go_unlabelled() -> None:
    frame = frame_of(
        [
            ("Power", "wind", 1000.0),
            ("Power", "solar", 10.0),
            ("Power", "ror", 2.0),
            ("Power", "biomass", 1.0),
            ("Heat", "boiler", 1.0),
            ("Carbon", "dac", 1.0),
            ("Hydrogen", "noise", 1e-9),
        ]
    )
    drawn = treemap(frame, "sector", "carrier", "EUR", order=["Power", "Heat"])
    [series] = drawn.option["series"]
    names = {g["name"]: [c["name"] for c in g["children"]] for g in series["data"]}
    # ror and biomass are under FOLD_SHARE, Heat and Carbon too; noise is gone
    assert names["Power"] == ["wind", "solar", "Other"]
    assert names["Other"] == ["boiler", "dac"]
    assert "Hydrogen" not in names
    solar = series["data"][0]["children"][1]
    assert solar["share"] < LABEL_SHARE
    assert solar["label"] == {"show": False}
    assert FOLD_SHARE == 0.005
    assert any("summed as Other" in n for n in drawn.notes)


def test_small_revenues_are_a_note_not_a_panel() -> None:
    frame = frame_of([("Power", "wind", 1000.0), ("Carbon", "co2", -2.0)])
    drawn = treemap(frame, "sector", "carrier", "EUR")
    assert len(drawn.option["series"]) == 1
    assert any("revenues of 2 EUR" in n for n in drawn.notes)


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(ChartRenderError, match="at most 1"):
        render_spec("cost_treemap", {}, f.records, f.networks)


def test_params_are_empty() -> None:
    with pytest.raises(ChartRenderError):
        render_spec("cost_treemap", {"x": 1}, [], ["n"])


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
    spec = render_spec("cost_treemap", {}, f.records, f.networks).model_dump()
    costs, revenues = spec["option"]["series"]
    assert (costs["name"], revenues["name"]) == ("System cost", "Revenues")

    def total(series: dict[str, Any]) -> float:
        return sum(c["value"] for g in series["data"] for c in g.get("children", [g]))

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
