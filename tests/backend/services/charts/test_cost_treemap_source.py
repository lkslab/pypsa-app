"""The cost treemap source: system cost by bus carrier, then carrier."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.sources import cost_treemap
from recordstats import StatisticsQuery, compute_statistics
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def render(store: FixtureStore, fixture: str) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("cost_treemap", {}, f.records, f.networks).model_dump()


def stub_pair_frame(monkeypatch: pytest.MonkeyPatch, frame: pd.DataFrame) -> None:
    monkeypatch.setattr(cost_treemap, "pair_frame", lambda *_a, **_k: (frame, "EUR"))


def leaves(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        leaf for group in spec["data"]["root"]["children"] for leaf in group["children"]
    ]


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


def test_two_levels_under_the_system_cost_root(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    assert spec["data"]["kind"] == "tree"
    root = spec["data"]["root"]
    assert (root["name"], root["dimension"], root["value"]) == (
        "system_cost",
        "total",
        None,
    )
    assert root["children"]
    for group in root["children"]:
        assert (group["dimension"], group["value"]) == ("bus_carrier", None)
        assert group["children"]
        for leaf in group["children"]:
            assert leaf["dimension"] == "carrier"
            assert isinstance(leaf["value"], float)
            assert leaf["value"] != 0
            assert leaf["children"] == []
            assert leaf["name"] in spec["carriers"] or leaf["name"] == "unassigned"


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(UnprocessableError, match="at most 1"):
        render_payload("cost_treemap", {}, f.records, f.networks)


def test_params_are_empty() -> None:
    with pytest.raises(UnprocessableError):
        render_payload("cost_treemap", {"x": 1}, [], ["n"])


def test_signed_leaves_drop_zeros_and_carry_the_net_total_note(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "bus_carrier": ["AC", "AC", "gas", "unassigned", "AC"],
            "carrier": ["wind", "load shedding", "gas", "export", "idle"],
            "value": [10.0, 6.0, 4.0, -7.5, 0.0],
        }
    )
    stub_pair_frame(monkeypatch, frame)
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render_payload("cost_treemap", {}, f.records, f.networks).model_dump()
    assert [g["name"] for g in spec["data"]["root"]["children"]] == [
        "AC",
        "gas",
        "unassigned",
    ]
    assert {leaf["name"]: leaf["value"] for leaf in leaves(spec)} == {
        "wind": 10.0,
        "load shedding": 6.0,
        "gas": 4.0,
        "export": -7.5,
    }
    assert sum(leaf["value"] for leaf in leaves(spec)) == pytest.approx(12.5)
    assert any("net system cost 12.5 EUR" in n for n in spec["notes"])


def test_net_cost_note_is_formatted(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "bus_carrier": ["AC", "AC"],
            "carrier": ["wind", "export"],
            "value": [2156758815.0, -1000.0],
        }
    )
    stub_pair_frame(monkeypatch, frame)
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render_payload("cost_treemap", {}, f.records, f.networks).model_dump()
    note = next(n for n in spec["notes"] if "net system cost" in n)
    assert "2156757815" not in note
    assert "2.16" in note


def test_every_value_zero_is_refused(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame({"bus_carrier": ["AC"], "carrier": ["wind"], "value": [0.0]})
    stub_pair_frame(monkeypatch, frame)
    f = stats_fixtures.get("ac_dc_meshed")
    with pytest.raises(UnprocessableError) as raised:
        render_payload("cost_treemap", {}, f.records, f.networks)
    assert raised.value.detail == "every value is zero; nothing to draw"


def test_no_note_without_revenues(stats_fixtures: FixtureStore) -> None:
    assert render(stats_fixtures, "storage_hvdc")["notes"] == []


def test_several_periods_or_scenarios_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="several periods"):
        render(stats_fixtures, "multi_period")
    with pytest.raises(UnprocessableError, match="several scenarios"):
        render(stats_fixtures, "stochastic_network")
