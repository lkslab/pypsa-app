"""The conversion graph recipe: carrier topology from the record."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.compilers import graph
from pypsa_app.backend.services.charts.registry import RECIPES, render_recipe
from pypsa_app.backend.services.charts.spec import ChartRenderError
from tests.helpers.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path


def record_of(network: pypsa.Network, tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(network, record)
    return record


def render(record: Path) -> dict[str, Any]:
    return render_recipe("conversion_graph", {}, [record], ["n"]).model_dump()


def test_registered_last_with_one_network() -> None:
    assert list(RECIPES)[-1] == "conversion_graph"
    assert RECIPES["conversion_graph"].max_networks == 1
    assert RECIPES["conversion_graph"].lint is False


def test_every_bus_carrier_is_a_hub(tmp_path: Path) -> None:
    spec = render(record_of(sited_network(), tmp_path))
    series = spec["option"]["series"][0]
    hubs = {
        n["colorKey"]["value"]
        for n in series["data"]
        if n["colorKey"]["dimension"] == "bus_carrier"
    }
    assert hubs == {"AC", "H2"}
    nodes = {(n["kind"], n["colorKey"]["value"]) for n in series["data"]}
    assert ("link", "electrolysis") in nodes
    assert ("link", "threeport") in nodes
    assert ("generator", "wind") in nodes
    assert ("storage", "hydrogen storage") in nodes
    assert ("storage", "battery") in nodes
    # transmission links touch one bus carrier only
    assert ("link", "H2 pipeline") not in nodes
    assert any("H2 pipeline" in note for note in spec["notes"])
    names = {n["name"] for n in series["data"]}
    assert len(names) == len(series["data"])
    for link in series["links"]:
        assert link["source"] in names
        assert link["target"] in names
        assert link["colorKey"]["dimension"] == "bus_carrier"


def test_conversion_link_runs_input_to_output(tmp_path: Path) -> None:
    series = render(record_of(sited_network(), tmp_path))["option"]["series"][0]
    edges = {(link["source"], link["target"]) for link in series["links"]}
    assert ("AC", "electrolysis") in edges
    assert ("electrolysis", "H2") in edges


def test_network_without_components_is_refused(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.add("Carrier", "AC")
    n.add("Bus", "b", carrier="AC")
    with pytest.raises(ChartRenderError, match="nothing to draw"):
        render(record_of(n, tmp_path))


def test_node_cap_keeps_hubs_and_notes() -> None:
    topology = graph.Topology(
        buses=["AC", "H2"],
        generators=[(f"gen{i}", "AC") for i in range(graph.MAX_NODES + 50)],
    )
    drawn, notes = graph.conversion_graph(topology)
    data = drawn.option["series"][0]["data"]
    assert len(data) == graph.MAX_NODES
    assert {n["name"] for n in data[:2]} == {"AC", "H2"}
    assert len(notes) == 1
    assert str(graph.MAX_NODES) in notes[0]
    names = {n["name"] for n in data}
    assert all(
        link["source"] in names and link["target"] in names
        for link in drawn.option["series"][0]["links"]
    )


def test_node_named_like_its_hub_is_qualified() -> None:
    topology = graph.Topology(buses=["gas"], generators=[("gas", "gas")])
    drawn, _ = graph.conversion_graph(topology)
    names = [n["name"] for n in drawn.option["series"][0]["data"]]
    assert names == ["gas", "gas (generator)"]
