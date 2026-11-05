"""The conversion graph source: carrier topology from the record."""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING, Any

import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.sources import conversion_graph as graph
from pypsa_app.backend.workdir.record import write_network_record
from tests.backend.services.charts.helpers import render_payload
from tests.support.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path


def record_of(network: pypsa.Network, tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(network, record)
    return record


def render(record: Path) -> dict[str, Any]:
    return render_payload("conversion_graph", {}, [record], ["n"]).model_dump()


def test_every_bus_carrier_is_a_hub(tmp_path: Path) -> None:
    spec = render(record_of(sited_network(), tmp_path))
    assert spec["data"]["kind"] == "graph"
    data = spec["data"]
    hubs = {n["id"] for n in data["nodes"] if n["dimension"] == "bus_carrier"}
    assert hubs == {"AC", "H2"}
    assert all(
        n["kind"] == "bus" for n in data["nodes"] if n["dimension"] == "bus_carrier"
    )
    nodes = {(n["kind"], n["id"]) for n in data["nodes"]}
    assert ("link", "electrolysis") in nodes
    assert ("link", "threeport") in nodes
    assert ("generator", "wind") in nodes
    assert ("storage", "hydrogen storage") in nodes
    assert ("storage", "battery") in nodes
    # transmission links touch one bus carrier only
    assert ("link", "H2 pipeline") not in nodes
    assert any("H2 pipeline" in note for note in spec["notes"])
    names = {n["name"] for n in data["nodes"]}
    assert len(names) == len(data["nodes"])
    assert {n["id"] for n in data["nodes"]} <= set(spec["carriers"]) | hubs
    for edge in data["edges"]:
        assert edge["source"] in names
        assert edge["target"] in names
        assert edge["bus_carrier"] in hubs


def test_nodes_carry_finite_unscaled_positions(tmp_path: Path) -> None:
    data = render(record_of(sited_network(), tmp_path))["data"]
    for node in data["nodes"]:
        assert math.isfinite(node["x"])
        assert math.isfinite(node["y"])
        assert node["x"] == round(node["x"], 4)
        assert node["y"] == round(node["y"], 4)
    xs = [n["x"] for n in data["nodes"]]
    ys = [n["y"] for n in data["nodes"]]
    # layout units, not pixels: a kamada-kawai component spans about two units
    assert max(xs) - min(xs) < 10
    assert max(ys) - min(ys) < 10
    assert len({(n["x"], n["y"]) for n in data["nodes"]}) == len(data["nodes"])


def test_conversion_link_runs_input_to_output(tmp_path: Path) -> None:
    data = render(record_of(sited_network(), tmp_path))["data"]
    edges = {(edge["source"], edge["target"]) for edge in data["edges"]}
    assert ("AC", "electrolysis") in edges
    assert ("electrolysis", "H2") in edges


def test_network_without_components_is_refused(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.add("Carrier", "AC")
    n.add("Bus", "b", carrier="AC")
    with pytest.raises(UnprocessableError, match="nothing to draw"):
        render(record_of(n, tmp_path))


def test_node_cap_keeps_hubs_and_notes() -> None:
    topology = graph.Topology(
        buses=["AC", "H2"],
        generators=[(f"gen{i}", "AC") for i in range(graph.MAX_NODES + 50)],
    )
    data, notes = graph.graph_data(topology)
    assert len(data.nodes) == graph.MAX_NODES
    assert {n.name for n in data.nodes[:2]} == {"AC", "H2"}
    assert len(notes) == 1
    assert str(graph.MAX_NODES) in notes[0]
    names = {n.name for n in data.nodes}
    assert all(e.source in names and e.target in names for e in data.edges)


def test_node_named_like_its_hub_is_qualified() -> None:
    topology = graph.Topology(buses=["gas"], generators=[("gas", "gas")])
    data, _ = graph.graph_data(topology)
    assert [n.name for n in data.nodes] == ["gas", "gas (generator)"]
    assert [n.id for n in data.nodes] == ["gas", "gas"]
    assert [n.dimension for n in data.nodes] == ["bus_carrier", "carrier"]
    assert [(e.source, e.target, e.bus_carrier) for e in data.edges] == [
        ("gas (generator)", "gas", "gas")
    ]
