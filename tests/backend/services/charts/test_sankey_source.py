"""The sankey source: flows from the engine's energy balance."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts import aggregate, limits
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import sankey as sankey_source
from pypsa_app.backend.services.charts.sources.sankey import (
    Edge,
    break_cycles,
    find_cycle,
)
from recordstats import (
    StatisticsFrame,
    StatisticsQuery,
    compute_statistics,
    is_mass_unit,
)
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("model_energy")


FIXTURES = ["ac_dc_meshed", "storage_hvdc", "model_energy"]


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("sankey", params, f.records, f.networks).model_dump()


def nodes(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["name"]: n for n in spec["data"]["nodes"]}


def links(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return spec["data"]["links"]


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
    """Links from the carrier's own node into a bus node (or its `back to` leaf)."""
    node = nodes(spec)
    drawn: dict[tuple[str, str], float] = {}
    for link in [*links(spec), *spec["data"]["returns"]]:
        target = link["target"]
        # a renamed source (`gas supply`, `X net discharge`) maps back to its carrier
        if (
            node[link["source"]]["id"] == link["carrier"]
            and node[link["target"]]["dimension"] == "bus_carrier"
        ):
            key = (link["carrier"], target)
            drawn[key] = drawn.get(key, 0.0) + link["value"]
    return drawn


def test_registered_after_attribute() -> None:
    names = list(SOURCES)
    assert names.index("sankey") < names.index("cost_treemap")
    assert names.index("cost_treemap") < names.index("capacity_map")
    assert names.index("attribute") < names.index("sankey")


@pytest.mark.parametrize("fixture", FIXTURES)
def test_supply_flows_equal_engine_supply(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    spec = render(stats_fixtures, fixture, threshold=0)
    drawn = drawn_supply(spec)
    expected = engine_supply(stats_fixtures, fixture)
    assert drawn.keys() == expected.keys()
    for key, value in expected.items():
        assert drawn[key] == pytest.approx(value, rel=1e-12, abs=1e-9)
    assert sum(drawn.values()) == pytest.approx(
        sum(expected.values()), rel=1e-12, abs=1e-9
    )


def test_every_node_carries_its_dimension_and_raw_id(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc")
    assert spec["data"]["kind"] == "sankey"
    names = nodes(spec)
    for node in names.values():
        # a node named apart from its carrier (`battery net charge`) keeps the raw id
        assert node["name"].startswith(node["id"])
        assert node["dimension"] in {"carrier", "bus_carrier"}
    for link in links(spec):
        assert link["source"] in names
        assert link["target"] in names
        assert link["carrier"] in spec["carriers"] or link["carrier"] == "unassigned"
    assert set(names) >= {"wind", "AC", "battery net charge"}
    assert names["AC"]["dimension"] == "bus_carrier"
    assert names["battery net charge"] == {
        "name": "battery net charge",
        "dimension": "carrier",
        "id": "battery",
    }
    assert links(spec) == sorted(
        links(spec), key=lambda x: (-x["value"], x["source"], x["target"])
    )


@pytest.mark.parametrize("fixture", FIXTURES)
def test_flows_always_carry_an_energy_unit(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    # Buses without a unit, or split between MWh_el and MWh_th, read as MWh, so
    # the client can scale the labels to TWh instead of printing bare numbers.
    unit = render(stats_fixtures, fixture)["unit"]
    assert unit is not None
    assert unit.startswith("MWh")


def test_focus_keeps_only_edges_touching_it(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "model_energy", bus_carrier="hydrogen", threshold=0)
    focused = links(spec)
    assert focused
    assert all("hydrogen" in (x["source"], x["target"]) for x in focused)
    full = render(stats_fixtures, "model_energy", threshold=0)
    assert len(links(full)) > len(focused)


def test_conversion_loop_is_broken_and_noted(stats_fixtures: FixtureStore) -> None:
    # electricity -> electrolysis -> hydrogen -> turbine -> electricity
    spec = render(stats_fixtures, "model_energy", threshold=0)
    assert any(n.startswith("loop broken") for n in spec["notes"])
    edges = [Edge(x["source"], x["target"], x["value"], "c") for x in links(spec)]
    assert find_cycle(edges) is None
    assert spec["data"]["returns"]
    assert not any(n.startswith("back to ") for n in nodes(spec))


def test_unknown_focus_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="bus_carrier"):
        render(stats_fixtures, "storage_hvdc", bus_carrier="nope")


def test_threshold_drops_small_flows_and_notes_them(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", threshold=0.1)
    assert all(x["source"] != "gas" and x["target"] != "gas" for x in links(spec))
    assert any("left out" in n for n in spec["notes"])
    assert not any(re.search(r"\d\.\d{4,}|\d{6,}", n) for n in spec["notes"])


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(UnprocessableError, match="at most 1"):
        render_payload("sankey", {}, f.records, f.networks)


def test_cycle_returns_the_weakest_edge_and_keeps_every_flow() -> None:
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
    assert not any("back to" in e.target for e in [*kept, *returns])
    assert sum(e.value for e in [*kept, *returns]) == sum(e.value for e in edges)
    assert len(notes) == 1
    assert "{carrier:c} -> {carrier:a}" in notes[0]
    assert notes[0].endswith(", drawn as a return pipe below the diagram")


def test_equal_cuts_merge_into_one_return() -> None:
    edges = [
        Edge("a", "b", 5.0, "x"),
        Edge("b", "a", 1.0, "x"),
        Edge("b", "c", 5.0, "x"),
        Edge("c", "b", 2.0, "x"),
    ]
    # cut b->a (1.0), then c->b (2.0), different edges, not merged
    _kept, returns, _notes = break_cycles(edges)
    assert sorted((e.source, e.target, e.value) for e in returns) == [
        ("b", "a", 1.0),
        ("c", "b", 2.0),
    ]
    twin = [
        Edge("a", "b", 9.0, "x"),
        Edge("b", "a", 1.0, "x"),
        Edge("b", "a", 2.0, "x"),
    ]
    kept, returns, _notes = break_cycles(twin)
    assert returns == [Edge("b", "a", 3.0, "x")]
    assert kept == [Edge("a", "b", 9.0, "x")]


def test_loop_note_amount_is_compact() -> None:
    edges = [
        Edge("a", "b", 2156758815.0, "x"),
        Edge("b", "a", 3156758815.0, "x"),
    ]
    _kept, _returns, notes = break_cycles(edges, "MWh")
    assert "2156758815" not in notes[0]
    assert "(2.16 PWh)" in notes[0]


def test_loop_note_names_bus_carriers_as_bus_carriers() -> None:
    edges = [Edge("AC", "b", 2.0, "x"), Edge("b", "AC", 1.0, "x")]
    _kept, _returns, notes = break_cycles(edges, "MWh", frozenset({"AC"}))
    assert "{bus_carrier:AC}" in notes[0]
    assert "{carrier:b}" in notes[0]


def test_self_named_flows_stay_drawn_under_their_own_nodes() -> None:
    rows = [
        ("rest", "gas", "gas", 5.0),  # the fossil gas generator on the gas bus
        ("rest", "rural heat", "rural heat", -3.0),  # a load on its own bus
        ("storage", "battery", "battery", 2.0),
        ("storage", "hydrogen", "AC", -1.0),
        ("link", "oil", "oil", 4.0),  # the bus's own port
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
        ("AC", "AC losses"): 4.0,
        ("DC", "DC losses"): 1.0,
    }
    assert own_ports == 1
    assert raw["gas supply"] == "gas"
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
    mass = {
        carrier
        for carrier, unit in sankey_source._bus_metadata(f.records[0]).values()
        if is_mass_unit(unit)
    }
    assert mass
    spec = render(stats_fixtures, fixture, threshold=0)
    names = set(nodes(spec))
    assert not names & set(mass)
    assert any(c in n and "not energy" in n for c in mass for n in spec["notes"])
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
    assert not any(
        is_mass_unit(unit)
        for _, unit in sankey_source._bus_metadata(f.records[0]).values()
    )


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


def test_several_periods_or_scenarios_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="several periods"):
        render(stats_fixtures, "multi_period")
    with pytest.raises(UnprocessableError, match="several scenarios"):
        render(stats_fixtures, "stochastic_network")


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
    monkeypatch.setattr(
        sankey_source,
        "_bus_metadata",
        lambda _: {"ac": ("AC", ""), "hydrogen": ("H2", "")},
    )
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar"],
            "bus": ["ac", "ac"],
            "value": [100.0, 1e-12],
        }
    )
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("carrier", "bus")),
    )
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    assert any("flows under" in n and "left out" in n for n in spec["notes"]), spec[
        "notes"
    ]


def test_focused_note_excludes_out_of_focus_noise(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sankey_source,
        "_bus_metadata",
        lambda _: {"ac": ("AC", ""), "hydrogen": ("H2", "")},
    )
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar", "gas"],
            "bus": ["ac", "ac", "hydrogen"],
            "value": [100.0, 1e-12, 1e-12],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        empty = frame.iloc[:0] if len(calls) > 1 else frame
        return StatisticsFrame(empty, "MWh", ("carrier", "bus"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0, bus_carrier="AC")
    notes = [n for n in spec["notes"] if "flows under" in n]
    assert len(notes) == 1
    assert notes[0].startswith("1 flows under"), notes


@pytest.mark.parametrize(
    ("other_unit", "value", "unit"), [("GWh", 1002.0, "MWh"), ("m³", 3.0, None)]
)
def test_bus_units_are_applied_before_summing_carrier_flows(
    stats_fixtures: FixtureStore,
    monkeypatch: pytest.MonkeyPatch,
    other_unit: str,
    value: float,
    unit: str | None,
) -> None:
    monkeypatch.setattr(
        sankey_source,
        "_bus_metadata",
        lambda _: {"a": ("AC", "MWh"), "b": ("AC", other_unit)},
    )
    frame = pd.DataFrame(
        {"carrier": ["wind", "wind"], "bus": ["a", "b"], "value": [2.0, 1.0]}
    )
    frames = {
        ("Generator",): frame,
        ("Load",): pd.DataFrame({"carrier": ["wind"], "bus": ["a"], "value": [-1.0]}),
    }
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda query, _: StatisticsFrame(
            frames.get(tuple(query.filters.components or ()), frame.iloc[:0]),
            None,
            ("carrier", "bus"),
        ),
    )
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    assert spec["unit"] == unit
    assert {
        (link["source"], link["target"]): link["value"]
        for link in [*links(spec), *spec["data"]["returns"]]
    } == {
        ("wind", "AC"): value,
        ("AC", "wind"): 1.0,
    }


@pytest.mark.parametrize("other_carrier", ["AC", "DC"])
def test_row_limit_counts_carrier_pairs_instead_of_buses(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch, other_carrier: str
) -> None:
    monkeypatch.setattr(limits, "MAX_ROWS", 1)
    monkeypatch.setattr(
        sankey_source,
        "_bus_metadata",
        lambda _: {"a": ("AC", "MWh"), "b": (other_carrier, "GWh")},
    )
    frame = pd.DataFrame(
        {"carrier": ["wind", "wind"], "bus": ["a", "b"], "value": [2.0, 1.0]}
    )
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda query, _: StatisticsFrame(
            frame if query.filters.components == ["Generator"] else frame.iloc[:0],
            None,
            ("carrier", "bus"),
        ),
    )
    if other_carrier == "DC":
        with pytest.raises(UnprocessableError, match="2 rows, above the 1 limit"):
            render(stats_fixtures, "ac_dc_meshed", threshold=0)
    else:
        spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
        assert [link["value"] for link in links(spec)] == [1002.0]
