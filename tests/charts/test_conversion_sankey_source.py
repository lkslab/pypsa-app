"""The conversion sankey source: the carrier topology as uniform flows."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.kernel.record import write_annotation, write_network_record
from pypsa_app.backend.services.charts.compilers.graph import Link, Topology
from pypsa_app.backend.services.charts.compilers.sankey import Edge, feedback_arcs
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.profile import SECTORS_ANNOTATION, SECTORS_FORMAT
from pypsa_app.backend.services.charts.sources.conversion_sankey import (
    RETURN_MARK,
    flows,
    node_names,
    storage_buses,
)
from tests.charts.helpers import render_spec
from tests.helpers.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa


def record_of(network: pypsa.Network, tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(network, record)
    return record


def render(record: Path, query: dict[str, Any] | None = None) -> dict[str, Any]:
    return render_spec("conversion_sankey", query or {}, [record], ["n"]).model_dump()


def test_registered_with_one_network() -> None:
    assert FORMS["conversion_sankey"]["conversion_sankey"].max_networks == 1


def test_every_flow_is_one_unit_from_supply_to_demand(tmp_path: Path) -> None:
    spec = render(record_of(sited_network(), tmp_path))
    [series] = spec["option"]["series"]
    edges = {(link["source"], link["target"]) for link in series["links"]}
    assert ("wind", "AC") in edges
    assert ("AC", "electrolysis") in edges
    assert ("electrolysis", "H2") in edges
    assert ("AC", "battery") in edges
    assert ("H2", "hydrogen storage") in edges
    # the load has no carrier: it is the AC bus's own demand
    assert ("AC", "AC load") in edges
    # transmission touches one bus carrier and is left out, as in the graph
    assert not any("H2 pipeline" in pair for pair in edges)
    assert {link["value"] for link in series["links"]} == {1.0}
    # the three-port link feeds the AC it draws from: a repeat, not a loop pipe
    assert ("threeport", f"AC{RETURN_MARK}") in edges
    assert "returns" not in series
    assert any("run back" in note for note in spec["notes"])
    assert series["amounts"] is False
    assert spec["unit"] is None
    assert spec["data"]["columns"] == ["source", "target", "carrier", "sector"]


def test_every_item_carries_both_colourings(tmp_path: Path) -> None:
    spec = render(record_of(sited_network(), tmp_path))
    option = spec["option"]
    assert option["colorings"] == ["carrier", "sector"]
    assert option["coloring"] == "carrier"
    [series] = option["series"]
    nodes = {n["name"]: n for n in series["data"]}
    assert nodes["AC"]["colorKey"] == {"dimension": "bus_carrier", "value": "AC"}
    assert nodes["AC"]["colorKeys"]["sector"] == {
        "dimension": "sector",
        "value": "Power",
    }
    assert nodes["AC load"]["nameKey"] == {"dimension": "carrier", "value": "AC"}
    assert nodes["electrolysis"]["colorKeys"]["sector"]["value"] == "Hydrogen"
    for item in series["links"]:
        assert item["colorKey"] == item["colorKeys"]["carrier"]
        assert item["colorKeys"]["sector"]["dimension"] == "sector"


def test_color_by_sector_opens_in_the_sector_colouring(tmp_path: Path) -> None:
    option = render(record_of(sited_network(), tmp_path), {"color_by": "sector"})[
        "option"
    ]
    assert option["coloring"] == "sector"
    [series] = option["series"]
    nodes = {n["name"]: n for n in series["data"]}
    assert nodes["wind"]["colorKey"] == {"dimension": "sector", "value": "Power"}
    # the name stays the carrier's whatever the colour
    assert nodes["wind"]["nameKey"] == {"dimension": "carrier", "value": "wind"}


def test_a_classification_colours_the_sectors(tmp_path: Path) -> None:
    record = record_of(sited_network(), tmp_path)
    write_annotation(
        record,
        SECTORS_ANNOTATION,
        {
            "format": SECTORS_FORMAT,
            "sectors": {
                "AC": {"sector": "Power", "confidence": 0.9},
                "H2": {"sector": "Hydrogen", "confidence": 0.9},
                "electrolysis": {"sector": "Industry", "confidence": 0.9},
            },
        },
    )
    spec = render(record, {"color_by": "sector"})
    [series] = spec["option"]["series"]
    nodes = {n["name"]: n["colorKey"]["value"] for n in series["data"]}
    assert nodes["electrolysis"] == "Industry"
    # a flow takes the sector of the bus carrier it touches
    links = {(lk["source"], lk["target"]): lk for lk in series["links"]}
    assert links[("electrolysis", "H2")]["colorKey"]["value"] == "Hydrogen"
    assert not any("no classification" in note for note in spec["notes"])


def test_a_pass_through_link_runs_straight_into_its_bus() -> None:
    found = Topology(
        buses=["gas", "gas for industry", "AC"],
        links=[
            Link("gas for industry", ["gas"], ["gas for industry"]),
            Link("OCGT", ["gas"], ["AC"]),
        ],
    )
    pairs = {(f.source, f.target) for f in flows(found)}
    assert (("bus", "gas"), ("bus", "gas for industry")) in pairs
    assert ("link", "gas for industry") not in {k for pair in pairs for k in pair}
    assert (("bus", "gas"), ("link", "OCGT")) in pairs


def test_a_node_sharing_its_bus_carriers_name_says_what_it_is() -> None:
    names = node_names(
        [
            ("bus", "gas"),
            ("bus", "AC"),
            ("generator", "gas"),
            ("storage", "battery"),
            ("load", "AC"),
        ]
    )
    assert names[("bus", "gas")] == "gas"
    assert names[("generator", "gas")] == "gas supply"
    assert names[("storage", "battery")] == "battery"
    assert names[("load", "AC")] == "AC load"


def test_feedback_arcs_cut_the_loop_where_it_runs_back() -> None:
    edges = [
        Edge("solar", "AC", 1.0, "solar"),
        Edge("AC", "electrolysis", 1.0, "electrolysis"),
        Edge("electrolysis", "H2", 1.0, "electrolysis"),
        Edge("H2", "fuel cell", 1.0, "fuel cell"),
        Edge("fuel cell", "AC", 1.0, "fuel cell"),
        Edge("H2", "demand", 1.0, "demand"),
    ]
    assert feedback_arcs(edges) == {("fuel cell", "AC")}


def test_a_storage_bus_hangs_off_the_bus_it_serves() -> None:
    found = Topology(
        buses=["AC", "battery", "H2"],
        generators=[("solar", "AC")],
        storage=[("battery", "battery"), ("H2 Store", "H2")],
        links=[
            Link("battery charger", ["AC"], ["battery"]),
            Link("battery discharger", ["battery"], ["AC"]),
            Link("electrolysis", ["AC"], ["H2"]),
            Link("fuel cell", ["H2"], ["AC"]),
        ],
        loads=[("AC", "AC")],
    )
    # H2 has a store but its links run to AC both ways only: it is AC's storage
    # too; the battery bus loses its charger and discharger to one flow
    assert storage_buses(found) == {"battery": "AC", "H2": "AC"}
    pairs = {(f.source, f.target) for f in flows(found)}
    assert (("bus", "AC"), ("bus", "battery")) in pairs
    assert not any(k[0] == "link" for pair in pairs for k in pair)


def test_a_deep_diagram_asks_for_room_per_column(tmp_path: Path) -> None:
    option = render(record_of(sited_network(), tmp_path))["option"]
    [series] = option["series"]
    assert series["nodeAlign"] == "left"
    assert option["minWidth"] > 0
