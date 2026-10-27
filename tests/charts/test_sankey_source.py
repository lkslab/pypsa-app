"""The sankey source: flows from the engine's energy balance."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts import aggregate
from pypsa_app.backend.services.charts.compilers import sankey as sankey_compiler
from pypsa_app.backend.services.charts.compilers.sankey import (
    Edge,
    break_cycles,
    find_cycle,
    sankey_panels,
)
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import sankey as sankey_source
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsFrame, StatisticsQuery
from tests.charts.helpers import render_spec
from tests.helpers.networks import example_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore

FIXTURES = ["ac_dc_meshed", "storage_hvdc", "model_energy"]


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("sankey", params, f.records, f.networks).model_dump()


def engine_supply(
    store: FixtureStore, fixture: str, *, skip: frozenset[str] = frozenset()
) -> dict[tuple[str, str], float]:
    """The engine's positive `(carrier, bus_carrier)` rows, summed over time.

    Rows whose bus carrier is in `skip` are left out, and so are those under
    the source's float-noise floor (1e-9 of the remaining total flow).
    """
    f = store.get(fixture)
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        groupby=["carrier", "bus_carrier"],
        groupby_time="sum",
    )
    frame = compute_statistics(query, f.records).frame
    frame = frame[~frame["bus_carrier"].isin(skip)]
    rows = frame[frame["value"] > 1e-9 * frame["value"].abs().sum()]
    return {
        (str(c), str(b)): float(v)
        for c, b, v in zip(
            rows["carrier"], rows["bus_carrier"], rows["value"], strict=True
        )
    }


def drawn_supply(spec: dict[str, Any]) -> dict[tuple[str, str], float]:
    """Links from the carrier's own node into a bus node, return arcs included."""
    series = spec["option"]["series"][0]
    node = {n["name"]: n["colorKey"] for n in series["data"]}
    drawn: dict[tuple[str, str], float] = {}
    for link in [*series["links"], *series.get("returns", [])]:
        target = link["target"]
        # a renamed source (`gas supply`, `X net discharge`) maps back to its carrier
        if (
            node[link["source"]]["value"] == link["colorKey"]["value"]
            and node[link["target"]]["dimension"] == "bus_carrier"
        ):
            key = (link["colorKey"]["value"], target)
            drawn[key] = drawn.get(key, 0.0) + link["value"]
    return drawn


def test_registered_after_attribute() -> None:
    names = list(SOURCES)
    assert names.index("sankey") < names.index("cost_treemap")
    assert names.index("cost_treemap") < names.index("capacity_map")
    assert names.index("attribute") < names.index("sankey")
    assert FORMS["sankey"]["sankey"].max_networks == 1


@pytest.mark.parametrize("fixture", FIXTURES)
def test_supply_flows_equal_engine_supply(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    # every step drawn: the parity is between the engine's rows and the edges
    spec = render(stats_fixtures, fixture, threshold=0, merge_chains=False)
    drawn = drawn_supply(spec)
    expected = engine_supply(stats_fixtures, fixture)
    assert drawn.keys() == expected.keys()
    for key, value in expected.items():
        assert drawn[key] == pytest.approx(value, abs=1e-9)
    assert sum(drawn.values()) == pytest.approx(sum(expected.values()), abs=1e-9)


def test_every_item_carries_color_key_and_raw_name(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", merge_chains=False)
    series = spec["option"]["series"][0]
    assert series["type"] == "sankey"
    for node in series["data"]:
        # a node named apart from its carrier (`battery net charge`) keeps the raw id
        assert node["name"].startswith(node["colorKey"]["value"])
        assert node["colorKey"]["dimension"] in {"carrier", "bus_carrier"}
    for link in series["links"]:
        assert link["colorKey"]["dimension"] == "carrier"
        assert link["source"] in {n["name"] for n in series["data"]}
    assert {n["name"] for n in series["data"]} >= {"wind", "AC", "battery net charge"}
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
    assert any("closes a loop" in n and "looping back" in n for n in spec["notes"])
    series = spec["option"]["series"][0]
    edges = [Edge(x["source"], x["target"], x["value"], "c") for x in series["links"]]
    assert find_cycle(edges) is None
    assert series["returns"]
    for arc in series["returns"]:
        assert arc["colorKey"]["dimension"] == "carrier"
        assert {arc["source"], arc["target"]} <= {n["name"] for n in series["data"]}
    # every node carries its full value, the return arcs included
    values = {n["name"]: n["value"] for n in series["data"]}
    flow_in: dict[str, float] = {}
    for x in [*series["links"], *series["returns"]]:
        flow_in[x["target"]] = flow_in.get(x["target"], 0.0) + x["value"]
    for name, total in flow_in.items():
        assert values[name] >= total - 1e-9


def test_unknown_focus_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="bus_carrier"):
        render(stats_fixtures, "storage_hvdc", bus_carrier="nope")


def test_threshold_pools_small_flows_as_other_and_notes_them(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", threshold=0.1)
    links = spec["option"]["series"][0]["links"]
    assert all(link["source"] != "gas" and link["target"] != "gas" for link in links)
    # pooled where the pool shows, left out where it stays under the floor
    assert any("small flows left out" in n for n in spec["notes"]), spec["notes"]


def test_pooled_small_flows_keep_every_bus_carrier_balanced(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # AC: 93 in from wind, 2 + 4 from two small generators; 90 out to a load,
    # 4.5 + 4.5 to two small links. The threshold is measured against AC's own
    # 99, not the network: the small flows pool per side and AC stays balanced.
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "ror", "oil", "demand", "heat pump", "electrolysis"],
            "bus_carrier": ["AC"] * 6,
            "value": [93.0, 2.0, 4.0, -90.0, -4.5, -4.5],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame if len(calls) == 1 else frame.iloc[:0]
        return StatisticsFrame(part, "MWh", ("carrier", "bus_carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0.05)
    links = spec["option"]["series"][0]["links"]
    into = {link["source"]: link["value"] for link in links if link["target"] == "AC"}
    out = {link["target"]: link["value"] for link in links if link["source"] == "AC"}
    assert into == {"wind net discharge": 93.0, "AC other supply": 6.0}
    assert out == {"demand net charge": 90.0, "AC other use": 9.0}
    assert sum(into.values()) == pytest.approx(sum(out.values()))
    nodes = {n["name"]: n for n in spec["option"]["series"][0]["data"]}
    assert nodes["AC other supply"]["colorKey"] == {
        "dimension": "carrier",
        "value": "AC",
    }
    assert nodes["AC"]["value"] == pytest.approx(99.0)
    assert any(
        n.startswith("4 small flows, each under 5%") and "“other” (15 MWh)" in n
        for n in spec["notes"]
    ), spec["notes"]


def test_flow_between_two_major_bus_carriers_is_never_pooled() -> None:
    edges = [
        Edge("wind", "AC", 100.0, "wind"),
        Edge("AC", "gas for industry", 30.0, "gas for industry"),
        Edge("gas for industry", "industry", 30.0, "industry"),
    ]
    raw: dict[str, str] = {}
    pooling = sankey_source._pool_small(edges, {"AC", "gas for industry"}, 0.1, raw)
    assert pooling.edges == edges
    assert (pooling.pooled, pooling.left_out, pooling.minor, raw) == (0, 0, (), {})


def test_minor_bus_carrier_folds_into_its_neighbours_other() -> None:
    # a home battery: 15 in from AC through a charger, 12 back through a
    # discharger; its own 15 is under a tenth of AC's 115, so its chain goes
    edges = [
        Edge("wind", "AC", 200.0, "wind"),
        Edge("AC", "charger", 15.0, "charger"),
        Edge("charger", "battery", 15.0, "charger"),
        Edge("battery", "discharger", 12.0, "discharger"),
        Edge("discharger", "AC", 12.0, "discharger"),
        Edge("AC", "demand", 180.0, "demand"),
        Edge("AC", "tiny", 10.0, "tiny"),
    ]
    raw: dict[str, str] = {}
    pooling = sankey_source._pool_small(edges, {"AC", "battery"}, 0.1, raw)
    drawn = {(e.source, e.target): e.value for e in pooling.edges}
    # the battery's 15 is under a tenth of AC's 212: what AC sends it pools
    # with the other small use (25, shown); what comes back (12) pools alone,
    # stays under AC's 21.2 and is left out, as are the battery's own flows
    assert drawn == {
        ("wind", "AC"): 200.0,
        ("AC", "AC other use"): 25.0,
        ("AC", "demand"): 180.0,
    }
    assert pooling.minor == ("battery",)
    assert (pooling.pooled, pooling.pooled_total) == (2, 25.0)
    assert (pooling.left_out, pooling.left_out_total) == (3, 39.0)
    assert raw == {"AC other use": "AC"}


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(ChartRenderError, match="at most 1"):
        render_spec("sankey", {}, f.records, f.networks)


def test_cycle_is_cut_into_a_return_arc_and_keeps_every_flow() -> None:
    edges = [
        Edge("a", "b", 5.0, "x"),
        Edge("b", "c", 4.0, "x"),
        Edge("c", "a", 1.0, "y"),
        Edge("c", "d", 3.0, "y"),
    ]
    assert find_cycle(edges) is not None
    kept, returns, notes = break_cycles(edges)
    assert find_cycle(kept) is None
    assert returns == [Edge("c", "a", 1.0, "y")]
    assert len(kept) == 3
    assert sum(e.value for e in [*kept, *returns]) == sum(e.value for e in edges)
    assert len(notes) == 1
    assert "C → A" in notes[0]
    assert "looping back" in notes[0]


def test_self_named_flows_stay_drawn_under_their_own_nodes() -> None:
    rows = [
        ("rest", "gas", "gas", 5.0),  # the fossil gas generator on the gas bus
        ("rest", "rural heat", "rural heat", -3.0),  # a load on its own bus
        ("storage", "battery", "battery", 2.0),
        ("storage", "hydrogen", "AC", -1.0),
        ("link", "oil", "oil", 4.0),  # the bus's own port
        ("link", "biomass", "biomass", -6.0),  # a plant named like its fuel bus
        ("link", "biomass", "AC", 3.0),
        ("link", "boiler", "gas", -5.0),
        ("link", "lossless", "AC", 1e-12),
        ("passive", "AC", "AC", -4.0),  # a line's loss, not an AC load
        ("passive", "DC", "DC", -1.0),
    ]
    edges, raw, own_ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert drawn == {
        ("gas supply", "gas"): 5.0,
        ("rural heat", "rural heat load"): 3.0,
        ("battery net discharge", "battery"): 2.0,
        ("AC", "hydrogen net charge"): 1.0,
        ("gas", "boiler"): 5.0,
        ("biomass", "biomass conversion"): 6.0,
        ("biomass conversion", "AC"): 3.0,
        ("AC", "AC losses"): 4.0,
        ("DC", "DC losses"): 1.0,
    }
    assert own_ports == 1
    assert raw["gas supply"] == "gas"
    assert raw["biomass conversion"] == "biomass"
    assert raw["hydrogen net charge"] == "hydrogen"
    assert all(
        e.carrier == raw.get(n, n)
        for e in edges
        for n in (e.source, e.target)
        if n != e.carrier and n in raw
    )


def test_same_name_generator_and_load_do_not_cancel() -> None:
    rows = [("rest", "heat", "heat", 5.0), ("rest", "heat", "heat", -3.0)]
    edges, _raw, _ports, _noise = sankey_source._edges(rows)
    assert {(e.source, e.target): e.value for e in edges} == {
        ("heat supply", "heat"): 5.0,
        ("heat", "heat load"): 3.0,
    }


def test_large_network_excludes_mass_and_keeps_self_named_flows(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = "carbon_management"
    f = stats_fixtures.get(fixture)
    mass = record_profile(f.records[0]).mass_bus_carriers
    assert mass
    spec = render(stats_fixtures, fixture, threshold=0, merge_chains=False)
    series = spec["option"]["series"][0]
    names = {n["name"] for n in series["data"]}
    assert not names & set(mass)
    assert any(
        c in n and "rather than energy" in n for c in mass for n in spec["notes"]
    )
    assert any(
        n.endswith((" supply", " load", " losses", " net charge", " net discharge"))
        for n in names
    )
    drawn = drawn_supply(spec)
    expected = engine_supply(stats_fixtures, fixture, skip=frozenset(mass))
    # a self-named key mixes components (and a link's own port is not drawn),
    # so exact parity is for the keys whose carrier differs from the bus carrier
    plain = {k: v for k, v in expected.items() if k[0] != k[1]}
    assert {k for k in drawn if k[0] != k[1]} == plain.keys()
    for key, value in plain.items():
        assert drawn[key] == pytest.approx(value, rel=1e-9, abs=1e-9)
    assert ("gas", "gas") in drawn
    assert "gas supply" in names


def test_energy_networks_have_no_mass_bus_carriers(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("model_energy")
    profile = record_profile(f.records[0])
    assert profile.mass_bus_carriers == {}
    assert profile.energy_only
    spec = render(stats_fixtures, "model_energy", threshold=0)
    assert not any("rather than energy" in n for n in spec["notes"])


def test_empty_and_missing_names_are_one_label(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["", np.nan, "wind", None],
            "bus_carrier": ["AC", "AC", "", np.nan],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("carrier", "bus_carrier")),
    )
    f = stats_fixtures.get("ac_dc_meshed")
    pair, _unit = aggregate.pair_frame(
        "energy_balance", ("carrier", "bus_carrier"), f.records, f.networks
    )
    got = {(c, b): v for c, b, v in pair.itertuples(index=False)}
    assert got == {
        ("unassigned", "AC"): 3.0,
        ("wind", "unassigned"): 3.0,
        ("unassigned", "unassigned"): 4.0,
    }
    assert "nan" not in {c for c, _ in got} | {b for _, b in got}


def test_several_scenarios_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="several scenarios"):
        render(stats_fixtures, "stochastic_network")


def test_multi_period_network_draws_one_panel_per_period(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "multi_period", threshold=0)
    option = spec["option"]
    titles = [t["text"] for t in option["title"]]
    assert titles == ["2030", "2035", "2040"]
    assert all(
        t["labelKey"] == {"dimension": "period", "value": t["text"]}
        for t in option["title"]
    )
    series = option["series"]
    assert [s["type"] for s in series] == ["sankey"] * 3
    tops = [s["top"] for s in series]
    assert tops == sorted(tops)
    assert len(set(tops)) == 3
    floors = [s["panelBottom"] for s in series]
    assert floors == sorted(floors)
    assert floors[-1] == spec["height"]
    # each panel is placed by top and bottom; the bottom margin reaches the chart's end
    assert series[-1]["bottom"] == 28
    assert spec["height"] > 900  # three panels, past the single-chart clamp
    for s in series:
        assert s["links"], "every period has flow"
    assert spec["data"]["columns"] == ["period", "source", "target", "value"]
    assert {row[0] for row in spec["data"]["rows"]} == {"2030", "2035", "2040"}
    assert all(
        n["colorKey"]["dimension"] in {"carrier", "bus_carrier"}
        for s in series
        for n in s["data"]
    )


def test_one_period_of_a_multi_period_network_draws_alone(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "multi_period", threshold=0, period=2035)
    assert "title" not in spec["option"]
    assert len(spec["option"]["series"]) == 1
    assert spec["data"]["columns"] == ["source", "target", "value"]
    assert any(
        "period 2035 drawn alone of 2030, 2035, 2040" in n for n in spec["notes"]
    )
    whole = render(stats_fixtures, "multi_period", threshold=0)
    middle = whole["option"]["series"][1]
    assert spec["option"]["series"][0]["links"] == middle["links"]


def test_period_must_exist_and_the_record_be_multi_period(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError, match="no period 2031") as caught:
        render(stats_fixtures, "multi_period", period=2031)
    assert "2030, 2035, 2040" in caught.value.detail
    with pytest.raises(ChartRenderError, match="one period"):
        render(stats_fixtures, "ac_dc_meshed", period=2030)


def test_sankey_panels_stack_with_titles_and_floors() -> None:
    edges = [Edge("a", "b", 1.0, "x")]
    keys = {"a": ("carrier", "a"), "b": ("bus_carrier", "b")}
    drawn, notes = sankey_panels(
        [("2030", edges, keys, {}), ("2040", edges, keys, {})], "MWh"
    )
    assert notes == []
    first, second = drawn.option["series"]
    # a title row, then the margin, above each panel; floors chain
    assert first["top"] == 24 + 28
    assert first["panelBottom"] == 24 + 300
    assert second["top"] == first["panelBottom"] + 24 + 28
    assert second["panelBottom"] == drawn.height == 2 * (24 + 300)
    assert first["bottom"] == drawn.height - first["panelBottom"] + 28
    assert second["bottom"] == 28
    assert [t["top"] for t in drawn.option["title"]] == [0, 324]


def test_unsolved_network_is_refused(tmp_path: Path) -> None:
    record = tmp_path / "unsolved"
    write_network_record(example_network("ac_dc_meshed"), record)
    with pytest.raises(ChartRenderError, match="not solved") as caught:
        render_spec("sankey", {}, [record], ["unsolved"])
    assert "optimised energy balance" in caught.value.detail


def test_nodes_are_laid_out_sector_by_sector(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the engine answers heat first and the carriers out of order; the drawing
    # still puts the Power bus carrier's flows before Heat's, the biggest first
    frame = pd.DataFrame(
        {
            "carrier": ["boiler", "wind", "CCGT", "resistive heater"],
            "bus_carrier": ["rural heat", "AC", "AC", "rural heat"],
            "value": [5.0, 2.0, 3.0, 1.0],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame if len(calls) == 1 else frame.iloc[:0]
        return StatisticsFrame(part, "MWh", ("carrier", "bus_carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    names = [n["name"] for n in spec["option"]["series"][0]["data"]]
    assert names == [
        "CCGT net discharge",
        "AC",
        "wind net discharge",
        "boiler net discharge",
        "rural heat",
        "resistive heater net discharge",
    ]


def test_cross_carrier_line_loss_reads_net_losses() -> None:
    rows = [("passive", "AC line", "AC", -4.0), ("passive", "AC", "AC", -1.0)]
    edges, raw, _ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert drawn == {("AC", "AC line net losses"): 4.0, ("AC", "AC losses"): 1.0}
    assert raw["AC line net losses"] == "AC line"


def test_noise_floor_rows_are_counted() -> None:
    rows = [("rest", "wind", "AC", 100.0), ("rest", "solar", "AC", 1e-12)]
    edges, _raw, _ports, noise = sankey_source._edges(rows)
    assert len(edges) == 1
    assert noise[0] == 1
    assert noise[1] == pytest.approx(1e-12)


def test_noise_floor_row_is_in_the_left_out_note(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar"],
            "bus_carrier": ["AC", "AC"],
            "value": [100.0, 1e-12],
        }
    )
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("carrier", "bus_carrier")),
    )
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    # float noise changes nothing a reader sees: the agent's details carry it
    assert not any("flows under" in n for n in spec["notes"]), spec["notes"]
    assert any("flows under" in n and "left out" in n for n in spec["details"]), spec[
        "details"
    ]


def test_focused_note_excludes_out_of_focus_noise(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar", "gas"],
            "bus_carrier": ["AC", "AC", "H2"],
            "value": [100.0, 1e-12, 1e-12],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        empty = frame.iloc[:0] if len(calls) > 1 else frame
        return StatisticsFrame(empty, "MWh", ("carrier", "bus_carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0, bus_carrier="AC")
    notes = [n for n in spec["details"] if "flows under" in n]
    assert len(notes) == 1
    assert notes[0].startswith("1 flows under"), notes


def test_load_named_like_another_bus_carrier_keeps_its_own_node() -> None:
    # GB: the loads on the AC buses carry the carrier `electricity`, which is
    # also the market buses' bus carrier; the load must not merge into that bus
    rows = [
        ("rest", "wind", "AC", 5.0),
        ("rest", "electricity", "AC", -5.0),
        ("rest", "local_market", "electricity", 3.0),
        ("link", "interconnector", "electricity", -3.0),
        ("link", "interconnector", "AC", 2.9),
    ]
    edges, raw, _ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert ("AC", "electricity load") in drawn
    assert ("AC", "electricity") not in drawn
    assert raw["electricity load"] == "electricity"
    # a link named like another bus carrier still chains through that bus
    assert ("electricity", "interconnector") in drawn
    assert ("interconnector", "AC") in drawn


def test_carrier_less_members_draw_as_the_bus_carriers_own(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pypsa-earth and the pypsa examples leave Load.carrier empty: that demand is
    # the AC bus's own load, not an "unassigned" node
    frame = pd.DataFrame(
        {
            "carrier": ["wind", np.nan, "", "mystery"],
            "bus_carrier": ["AC", "AC", "H2", "AC"],
            "value": [10.0, -8.0, 1.0, -2.0],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame if len(calls) == 1 else frame.iloc[:0]
        return StatisticsFrame(part, "MWh", ("carrier", "bus_carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    names = {n["name"] for n in spec["option"]["series"][0]["data"]}
    # the first engine call is the storage kind, so the bus's own rows net
    assert "AC net charge" in names
    assert "H2 net discharge" in names
    assert "unassigned" not in names
    assert any(
        n.startswith("2 flows with no carrier of their own") for n in spec["notes"]
    )


def test_pooled_amounts_read_in_a_scaled_unit(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a sector network's pools run to tens of TWh: never 4.5e+07 MWh
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "ror", "oil", "demand"],
            "bus_carrier": ["AC"] * 4,
            "value": [93e6, 2e6, 4e6, -99e6],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame if len(calls) == 1 else frame.iloc[:0]
        return StatisticsFrame(part, "MWh", ("carrier", "bus_carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0.05)
    assert any("(6 TWh)" in n for n in spec["notes"]), spec["notes"]
    assert not any("e+" in n for n in spec["notes"]), spec["notes"]


def _keys(edges: list[Edge], buses: set[str]) -> dict[str, tuple[str, str]]:
    """Each node's colorKey as the source assigns it: a bus by its own name,
    a renamed node (`gas supply`) by the carrier its name starts with."""
    keys: dict[str, tuple[str, str]] = {}
    for e in edges:
        for node in (e.source, e.target):
            if node in buses:
                keys[node] = ("bus_carrier", node)
            else:
                named = [b for b in buses if node.startswith(f"{b} ")]
                raw = max(named, key=len, default=node)
                keys[node] = ("carrier", raw)
    return keys


def _merge(
    edges: list[Edge], buses: set[str]
) -> tuple[dict[tuple[str, str], float], dict[str, list[str]]]:
    merged, members = sankey_source.merge_chains(edges, _keys(edges, buses), buses)
    drawn: dict[tuple[str, str], float] = {}
    for e in merged:
        drawn[e.source, e.target] = drawn.get((e.source, e.target), 0.0) + e.value
    return drawn, members


def test_merge_draws_a_one_to_one_chain_as_its_bus() -> None:
    # oil primary supply -> oil primary -> oil refining -> oil, which more feed
    buses = {"oil primary", "oil"}
    drawn, members = _merge(
        [
            Edge("oil primary supply", "oil primary", 10.0, "oil primary"),
            Edge("oil primary", "oil refining", 10.0, "oil refining"),
            Edge("oil refining", "oil", 9.0, "oil refining"),
            Edge("biomass to liquid", "oil", 2.0, "biomass to liquid"),
            Edge("oil", "kerosene", 6.0, "kerosene"),
            Edge("oil", "naphtha", 5.0, "naphtha"),
        ],
        buses,
    )
    assert drawn == {
        ("oil primary", "oil"): 9.0,
        ("biomass to liquid", "oil"): 2.0,
        ("oil", "kerosene"): 6.0,
        ("oil", "naphtha"): 5.0,
    }
    assert members == {"oil primary": ["oil primary supply", "oil refining"]}


def test_merge_keeps_a_whole_flow_as_a_flow() -> None:
    # nothing else touches this chain: it splits after its first bus carrier
    buses = {"coal", "coal for industry"}
    drawn, members = _merge(
        [
            Edge("coal supply", "coal", 4.0, "coal"),
            Edge("coal", "coal for industry", 4.0, "coal for industry"),
            Edge("coal for industry", "coal for industry load", 4.0, "coal"),
        ],
        buses,
    )
    assert drawn == {("coal", "coal for industry"): 4.0}
    assert members == {
        "coal": ["coal supply"],
        "coal for industry": ["coal for industry load"],
    }


def test_merge_names_a_chain_by_the_demand_it_ends_in() -> None:
    buses = {"low voltage", "EV battery"}
    drawn, members = _merge(
        [
            Edge("solar", "low voltage", 8.0, "solar"),
            Edge("low voltage", "BEV charger", 3.0, "BEV charger"),
            Edge("low voltage", "electricity", 5.0, "electricity"),
            Edge("BEV charger", "EV battery", 3.0, "BEV charger"),
            Edge("EV battery", "land transport EV", 3.0, "land transport EV"),
        ],
        buses,
    )
    assert ("low voltage", "land transport EV") in drawn
    assert members["land transport EV"] == ["BEV charger", "EV battery"]


def test_merge_joins_the_steps_the_convention_letters_alike() -> None:
    # the distribution grid link and the low voltage bus read "Distribution
    # grid"; rooftop solar also feeds the bus, so this is not one-to-one
    buses = {"AC", "low voltage"}
    drawn, members = _merge(
        [
            Edge("wind", "AC", 6.0, "wind"),
            Edge("solar", "AC", 3.0, "solar"),
            Edge("AC", "electricity distribution grid", 6.0, "grid"),
            Edge("AC", "AC load", 3.0, "AC"),
            Edge("electricity distribution grid", "low voltage", 6.0, "grid"),
            Edge("solar rooftop", "low voltage", 2.0, "solar rooftop"),
            Edge("low voltage", "electricity", 5.0, "electricity"),
            Edge("low voltage", "heat pump", 3.0, "heat pump"),
        ],
        buses,
    )
    assert drawn[("AC", "low voltage")] == 6.0
    assert members == {"low voltage": ["electricity distribution grid"]}


def test_merge_keeps_a_bus_and_its_load_apart_when_the_bus_feeds_more() -> None:
    buses = {"gas"}
    drawn, members = _merge(
        [
            Edge("gas supply", "gas", 5.0, "gas"),
            Edge("biogas", "gas", 1.0, "biogas"),
            Edge("gas", "gas load", 2.0, "gas"),
            Edge("gas", "boiler", 4.0, "boiler"),
        ],
        buses,
    )
    assert members == {}
    assert len(drawn) == 4


def test_merge_leaves_a_loop_drawable() -> None:
    # electricity -> electrolysis -> hydrogen -> turbine -> electricity: the
    # chain folds into hydrogen, and the loop it closes is still cut as an arc
    buses = {"AC", "H2"}
    edges = [
        Edge("wind", "AC", 10.0, "wind"),
        Edge("AC", "electrolysis", 4.0, "electrolysis"),
        Edge("electrolysis", "H2", 3.0, "electrolysis"),
        Edge("H2", "turbine", 3.0, "turbine"),
        Edge("turbine", "AC", 1.5, "turbine"),
        Edge("AC", "AC load", 7.5, "AC"),
    ]
    merged, members = sankey_source.merge_chains(edges, _keys(edges, buses), buses)
    assert members == {"H2": ["electrolysis", "turbine"]}
    assert all(e.source != e.target for e in merged)
    kept, returns, _notes = break_cycles(merged)
    assert find_cycle(kept) is None
    assert len(returns) == 1


def test_merged_sankey_needs_fewer_columns_and_says_what_it_merged(
    stats_fixtures: FixtureStore,
) -> None:
    every = render(stats_fixtures, "carbon_management", merge_chains=False)
    merged = render(stats_fixtures, "carbon_management")

    def columns_of(spec: dict[str, Any]) -> int:
        series = spec["option"]["series"][0]
        edges = [
            Edge(x["source"], x["target"], x["value"], "") for x in series["links"]
        ]
        return max(sankey_compiler.columns(edges).values()) + 1

    assert columns_of(merged) < columns_of(every)
    assert merged["option"]["minWidth"] < every["option"]["minWidth"]
    nodes = merged["option"]["series"][0]["data"]
    names = {n["name"] for n in nodes}
    taken = [m for n in nodes for m in n.get("members", [])]
    assert taken
    # a merged-away node is drawn nowhere, and the one that took it in is
    assert not names & set(taken)
    assert names < {n["name"] for n in every["option"]["series"][0]["data"]}


def test_sankey_tooltip_leaves_the_lettering_to_the_client(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    assert spec["option"]["tooltip"] == {"trigger": "item"}
    assert spec["unit"]


def test_merge_never_folds_away_a_source() -> None:
    # wind alone feeds AC: it is what produces, so it stays drawn
    buses = {"AC"}
    drawn, members = _merge(
        [
            Edge("wind", "AC", 10.0, "wind"),
            Edge("AC", "AC load", 8.0, "AC"),
            Edge("AC", "battery net charge", 2.0, "battery"),
        ],
        buses,
    )
    assert members == {}
    assert ("wind", "AC") in drawn
