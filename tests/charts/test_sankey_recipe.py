"""The sankey recipe: flows from the engine's energy balance."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.services.charts.compilers.sankey import (
    Edge,
    break_cycles,
    find_cycle,
)
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore

FIXTURES = ["ac_dc_meshed", "storage_hvdc"]


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_recipe("sankey", params, f.records, f.networks).model_dump()


def supply_sum(store: FixtureStore, fixture: str) -> float:
    f = store.get(fixture)
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        groupby=["carrier", "bus_carrier"],
        groupby_time="sum",
    )
    values = compute_statistics(query, f.records).frame["value"]
    return float(values[values > 0].sum())


def test_registered_after_attribute() -> None:
    names = list(RECIPES)
    assert names[-2:] == ["sankey", "cost_treemap"]
    assert names.index("attribute") < names.index("sankey")
    assert RECIPES["sankey"].max_networks == 1
    assert RECIPES["sankey"].lint is False


@pytest.mark.parametrize("fixture", FIXTURES)
def test_supply_flows_equal_engine_supply(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    spec = render(stats_fixtures, fixture, threshold=0)
    series = spec["option"]["series"][0]
    nodes = {n["name"] for n in series["data"]}
    # a supply edge is carrier -> bus carrier: its target is a bus carrier
    bus_nodes = {
        n["name"] for n in series["data"] if n["colorKey"]["dimension"] == "bus_carrier"
    }
    supplied = sum(
        link["value"]
        for link in series["links"]
        if link["target"] in bus_nodes and link["source"] in nodes
    )
    assert supplied == pytest.approx(supply_sum(stats_fixtures, fixture), abs=1e-9)


def test_every_item_carries_color_key_and_raw_name(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    series = spec["option"]["series"][0]
    assert series["type"] == "sankey"
    for node in series["data"]:
        assert node["colorKey"]["value"] == node["name"]
        assert node["colorKey"]["dimension"] in {"carrier", "bus_carrier"}
    for link in series["links"]:
        assert link["colorKey"]["dimension"] == "carrier"
        assert link["source"] in {n["name"] for n in series["data"]}
    assert {n["name"] for n in series["data"]} >= {"wind", "AC", "battery"}
    assert "color" not in str(spec["option"]).lower().replace("colorkey", "")


def test_focus_keeps_only_edges_touching_it(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures, "model_energy", bus_carrier="hydrogen-Carrier", threshold=0
    )
    links = spec["option"]["series"][0]["links"]
    assert links
    assert all("hydrogen-Carrier" in (link["source"], link["target"]) for link in links)
    full = render(stats_fixtures, "model_energy", threshold=0)
    assert len(full["option"]["series"][0]["links"]) > len(links)


def test_conversion_loop_is_broken_and_noted(stats_fixtures: FixtureStore) -> None:
    # electricity -> electrolysis -> hydrogen -> turbine -> electricity
    spec = render(stats_fixtures, "model_energy", threshold=0)
    assert any(n.startswith("loop broken") for n in spec["notes"])
    links = spec["option"]["series"][0]["links"]
    edges = [Edge(x["source"], x["target"], x["value"], "c") for x in links]
    assert find_cycle(edges) is None


def test_unknown_focus_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="bus_carrier"):
        render(stats_fixtures, "storage_hvdc", bus_carrier="nope")


def test_threshold_drops_small_flows_and_notes_them(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", threshold=0.1)
    links = spec["option"]["series"][0]["links"]
    assert all(link["source"] != "gas" and link["target"] != "gas" for link in links)
    assert any("left out" in n for n in spec["notes"])


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(ChartRenderError, match="at most 1"):
        render_recipe("sankey", {}, f.records, f.networks)


def test_cycle_breaks_the_smallest_edge_with_a_note() -> None:
    edges = [
        Edge("a", "b", 5.0, "x"),
        Edge("b", "c", 4.0, "x"),
        Edge("c", "a", 1.0, "y"),
        Edge("c", "d", 3.0, "y"),
    ]
    assert find_cycle(edges) is not None
    kept, notes = break_cycles(edges)
    assert find_cycle(kept) is None
    assert Edge("c", "a", 1.0, "y") not in kept
    assert len(kept) == 3
    assert len(notes) == 1
    assert "c -> a" in notes[0]
