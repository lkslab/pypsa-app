"""The conversion graph source: carrier topology from the record."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_annotation, write_network_record
from pypsa_app.backend.services.charts.compilers import graph
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.profile import SECTORS_ANNOTATION, SECTORS_FORMAT
from pypsa_app.backend.services.charts.spec import ChartRenderError
from tests.charts.helpers import render_spec
from tests.helpers.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path


def record_of(network: pypsa.Network, tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(network, record)
    return record


def render(record: Path) -> dict[str, Any]:
    return render_spec("conversion_graph", {}, [record], ["n"]).model_dump()


def test_registered_with_one_network() -> None:
    assert FORMS["conversion_graph"]["conversion_graph"].max_networks == 1


def test_every_bus_carrier_is_a_hub(tmp_path: Path) -> None:
    spec = render(record_of(sited_network(), tmp_path))
    series = spec["option"]["series"][0]
    hubs = {n["name"] for n in series["data"] if n["kind"] == "bus"}
    assert hubs == {"AC", "H2"}
    drawn = [n for n in series["data"] if n["kind"] != graph.FRAME_KIND]
    nodes = {(n["kind"], n["name"]) for n in drawn}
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
        assert link["colorKey"]["dimension"] == "sector"
    # the name rules place the hubs, the electrolysis link by name, wind by its bus
    sectors = {n["name"]: n["sector"] for n in drawn}
    assert sectors["AC"] == "Power"
    assert sectors["H2"] == "Hydrogen"
    assert sectors["wind"] == "Power"
    assert sectors["hydrogen storage"] == "Hydrogen"
    assert [e["name"] for e in series["sectors"]] == ["Power", "Hydrogen"]
    assert spec["data"]["columns"] == ["source", "target", "bus_carrier", "sector"]
    assert any("no classification" in note for note in spec["notes"])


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
    data = [
        n for n in drawn.option["series"][0]["data"] if n["kind"] != graph.FRAME_KIND
    ]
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
    assert names[:2] == ["gas", "gas (generator)"]


def test_a_classification_places_the_nodes(tmp_path: Path) -> None:
    record = record_of(sited_network(), tmp_path)
    write_annotation(
        record,
        SECTORS_ANNOTATION,
        {
            "format": SECTORS_FORMAT,
            "sectors": {
                "AC": {"sector": "Power", "confidence": 0.9},
                "H2": {"sector": "Hydrogen", "confidence": 0.9},
                "wind": {"sector": "Transport", "confidence": 0.4},
                "electrolysis": {"sector": "Industry", "confidence": 0.9},
                "battery": {"sector": "Other", "confidence": 0.9},
            },
        },
    )
    spec = render(record)
    series = spec["option"]["series"][0]
    sectors = {n["name"]: n["sector"] for n in series["data"]}
    assert sectors["wind"] == "Transport"
    assert sectors["electrolysis"] == "Industry"
    assert sectors["battery"] == "Other"
    # an unclassified carrier still falls back to the rules, then its bus
    assert sectors["hydrogen storage"] == "Hydrogen"
    assert [e["name"] for e in series["sectors"]] == [
        "Power",
        "Transport",
        "Industry",
        "Hydrogen",
        "Other",
    ]
    assert not any("no classification" in note for note in spec["notes"])
    assert any(note == "classified with low confidence: wind" for note in spec["notes"])
