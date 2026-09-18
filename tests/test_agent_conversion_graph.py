"""The conversion graph template: a network's carrier structure as a graph."""

import json

import pytest

from pypsa_app.backend.services.agent import figure_templates as ft
from pypsa_app.backend.services.agent.figure_spec import validate_figure

MAX_BYTES = 8 * 1024 * 1024

# A slice of a sector-coupled pypsa-eur network: the battery store carries
# its bus's name, the CHP has three outputs, electrolysis a side product.
PAYLOAD = {
    "buses": ["AC", "urban central heat"],
    "generators": [
        {"name": "onwind", "bus": "AC"},
        {"name": "gas", "bus": "gas"},
    ],
    "storage": [
        {"name": "battery", "bus": "battery"},
        {"name": "PHS", "bus": "AC"},
    ],
    "links": [
        {"name": "battery charger", "inputs": ["AC"], "outputs": ["battery"]},
        {"name": "battery discharger", "inputs": ["battery"], "outputs": ["AC"]},
        {
            "name": "urban central gas CHP",
            "inputs": ["gas"],
            "outputs": ["AC", "urban central heat", "co2"],
        },
        {"name": "H2 Electrolysis", "inputs": ["AC"], "outputs": ["H2"]},
        {
            "name": "urban central air heat pump",
            "inputs": ["AC"],
            "outputs": ["urban central heat"],
        },
    ],
    "sectors": {
        "AC": "Power",
        "battery": "Power",
        "urban central heat": "Heat",
        "gas": "Fuels",
        "H2": "Hydrogen",
    },
}


def _series(figure: dict) -> dict:
    return figure["option"]["series"][0]


def _node(figure: dict, name: str) -> dict:
    return next(n for n in _series(figure)["data"] if n["name"] == name)


def test_draws_one_graph_series_with_fixed_positions() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    assert validate_figure(json.dumps(figure).encode(), max_bytes=MAX_BYTES)
    series = _series(figure)
    assert series["type"] == "graph"
    assert series["layout"] == "none"
    assert series["roam"] is True
    assert series["labelLayout"] == {"hideOverlap": True}
    assert series["edgeSymbol"] == ["none", "arrow"]
    assert all({"x", "y"} <= set(node) for node in series["data"])
    assert figure["datasets"] == {}


def test_buses_first_then_links_generators_and_storage_as_shaped_nodes() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    kinds = [n["kind"] for n in _series(figure)["data"]]
    assert kinds == ["bus"] * 6 + ["link"] * 5 + ["generator"] * 2 + ["storage"] * 2
    # Listed buses keep their order; the ones the edges name follow.
    buses = [n["name"] for n in _series(figure)["data"] if n["kind"] == "bus"]
    assert buses == ["AC", "urban central heat", "gas", "battery", "co2", "H2"]
    assert _node(figure, "AC")["symbol"] == "circle"
    assert _node(figure, "AC")["label"]["fontWeight"] == "bold"
    assert _node(figure, "H2 Electrolysis")["symbol"] == "rect"
    assert _node(figure, "onwind")["symbol"] == "triangle"
    assert _node(figure, "PHS")["symbol"] == "diamond"


def test_edges_run_into_buses_out_of_links_and_both_ways_for_storage() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    links = {(e["source"], e["target"]): e["carrier"] for e in _series(figure)["links"]}
    assert links[("onwind", "AC")] == "AC"
    assert links[("AC", "PHS")] == "AC"
    assert links[("PHS", "AC")] == "AC"
    assert links[("gas", "urban central gas CHP")] == "gas"
    assert links[("urban central gas CHP", "AC")] == "AC"
    assert links[("urban central gas CHP", "co2")] == "co2"
    assert (
        links[("urban central gas CHP", "urban central heat")] == "urban central heat"
    )
    # Every edge names the bus carrier it touches, the client's colour key.
    names = {n["name"]: n for n in _series(figure)["data"]}
    for (source, target), carrier in links.items():
        bus = names[source] if names[source]["kind"] == "bus" else names[target]
        assert bus["kind"] == "bus"
        assert bus["carrier"] == carrier


def test_a_store_named_like_its_bus_is_qualified_and_the_bus_keeps_the_name() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    store = _node(figure, "battery (storage)")
    assert store["carrier"] == "battery"
    assert _node(figure, "battery")["kind"] == "bus"
    assert _node(figure, "gas (generator)")["carrier"] == "gas"
    links = {(e["source"], e["target"]) for e in _series(figure)["links"]}
    assert ("battery", "battery (storage)") in links
    assert ("battery (storage)", "battery") in links
    assert ("gas (generator)", "gas") in links
    assert len({n["name"] for n in _series(figure)["data"]}) == len(
        _series(figure)["data"]
    )


def test_nodes_are_filled_by_sector_and_inherit_it_from_their_bus() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    order = figure["option"]["legend"][0]["data"]
    # Given order first, then the unmapped bus as "other", grey, last.
    assert order == ["Power", "Heat", "Fuels", "Hydrogen", "other"]
    categories = _series(figure)["categories"]
    assert [c["name"] for c in categories] == order
    assert categories[-1]["itemStyle"]["color"] == "#8c8c8c"
    palette = [c for c in ft.SCENARIO_PALETTE if c != "#8c8c8c"]
    assert [c["itemStyle"]["color"] for c in categories[:-1]] == palette[:4]

    def sector(name: str) -> str:
        return order[_node(figure, name)["category"]]

    assert sector("AC") == "Power"
    assert sector("onwind") == "Power"  # from its bus
    assert sector("PHS") == "Power"
    assert sector("battery (storage)") == "Power"
    assert sector("urban central air heat pump") == "Heat"  # first output
    assert sector("urban central gas CHP") == "Power"
    assert sector("gas (generator)") == "Fuels"
    assert sector("co2") == "other"
    for node in _series(figure)["data"]:
        assert (
            node["itemStyle"]["color"]
            == categories[node["category"]]["itemStyle"]["color"]
        )
    # The series carries its own colour so the client leaves the nodes alone.
    assert _series(figure)["itemStyle"]["color"] == "#8c8c8c"


def test_the_legend_ends_with_a_shape_key_backed_by_a_data_less_series() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    sectors, shapes = figure["option"]["legend"]
    assert sectors["top"] == 0
    assert shapes["bottom"] == 0
    assert shapes["selectedMode"] is False
    entries = shapes["data"]
    assert entries == [
        {"name": "Bus carrier", "icon": "circle"},
        {"name": "Link", "icon": "rect"},
        {"name": "Generator", "icon": "triangle"},
        {"name": "Storage", "icon": "diamond"},
    ]
    key = figure["option"]["series"][1]
    assert key["type"] == "graph"
    assert key["data"] == []
    assert key["silent"] is True
    assert [c["name"] for c in key["categories"]] == [e["name"] for e in entries]
    assert [c["symbol"] for c in key["categories"]] == [e["icon"] for e in entries]
    assert {c["itemStyle"]["color"] for c in key["categories"]} == {"#6b7280"}


def test_a_node_sector_of_its_own_beats_the_bus_sector() -> None:
    payload = {**PAYLOAD, "sectors": {**PAYLOAD["sectors"], "PHS": "Hydro"}}
    figure = ft.draw("conversion_graph", payload)

    order = figure["option"]["legend"][0]["data"]
    assert order[_node(figure, "PHS")["category"]] == "Hydro"


def test_without_sectors_everything_is_other() -> None:
    figure = ft.draw("conversion_graph", {**PAYLOAD, "sectors": {}})

    assert figure["option"]["legend"][0]["data"] == ["other"]
    assert {n["category"] for n in _series(figure)["data"]} == {0}


def test_layout_is_deterministic_spans_the_card_and_grows_with_the_nodes() -> None:
    first = ft.draw("conversion_graph", PAYLOAD)
    second = ft.draw("conversion_graph", PAYLOAD)

    assert first == second
    xs = [n["x"] for n in _series(first)["data"]]
    ys = [n["y"] for n in _series(first)["data"]]
    assert (min(xs), max(xs)) == (0, 690)
    assert min(ys) == 0
    assert max(ys) > 0
    assert first["height"] == 448
    big = {
        **PAYLOAD,
        "generators": [{"name": f"g{i}", "bus": "AC"} for i in range(100)],
    }
    assert ft.draw("conversion_graph", big)["height"] > first["height"]


def test_labels_near_the_right_edge_sit_on_the_left() -> None:
    figure = ft.draw("conversion_graph", PAYLOAD)

    for node in _series(figure)["data"]:
        position = node.get("label", {}).get("position")
        assert position == ("left" if node["x"] > 0.8 * 690 else None), node["name"]
    assert any(n.get("label", {}).get("position") for n in _series(figure)["data"])


def test_disconnected_components_sit_side_by_side() -> None:
    payload = {
        "generators": [{"name": "onwind", "bus": "AC"}, {"name": "gas", "bus": "gas"}],
        "storage": [{"name": "H2 Store", "bus": "H2"}],
    }
    figure = ft.draw("conversion_graph", payload)

    by_name = {n["name"]: n for n in _series(figure)["data"]}
    # Three two-node components side by side, no two nodes on one spot.
    assert (
        by_name["AC"]["x"] < by_name["H2"]["x"]
        or by_name["gas"]["x"] < by_name["H2"]["x"]
    )
    assert len({(n["x"], n["y"]) for n in _series(figure)["data"]}) == 6


def test_refuses_an_empty_graph_a_duplicate_and_a_giant() -> None:
    with pytest.raises(ft.FigureTemplateError, match="nothing to draw"):
        ft.draw("conversion_graph", {"buses": ["AC", "gas"]})
    with pytest.raises(
        ft.FigureTemplateError, match="generator 'onwind' is listed twice"
    ):
        ft.draw(
            "conversion_graph",
            {"generators": [{"name": "onwind", "bus": "AC"}] * 2},
        )
    with pytest.raises(ft.FigureTemplateError, match="exceed the 400"):
        ft.draw(
            "conversion_graph",
            {"generators": [{"name": f"g{i}", "bus": "AC"} for i in range(400)]},
        )
    with pytest.raises(ft.FigureTemplateError, match=r"links\.0\.inputs"):
        ft.draw(
            "conversion_graph",
            {"links": [{"name": "x", "inputs": [], "outputs": ["AC"]}]},
        )
