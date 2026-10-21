"""The conversion graph compiler: every node in its sector's ellipse."""

from __future__ import annotations

from typing import Any

from pypsa_app.backend.services.charts.compilers import graph
from pypsa_app.backend.services.charts.compilers.graph import (
    FRAME_KIND,
    Link,
    Topology,
    conversion_graph,
    sector_order,
)
from pypsa_app.backend.services.charts.sectors import OTHER, SECTORS


def _sector_topology() -> tuple[Topology, dict[graph.Key, str]]:
    topology = Topology(
        buses=["AC", "H2", "gas", "co2"],
        generators=[("wind", "AC"), ("solar", "AC"), ("gas well", "gas")],
        storage=[("battery", "AC"), ("H2 store", "H2")],
        links=[
            Link("electrolysis", ["AC"], ["H2"]),
            Link("OCGT", ["gas"], ["AC", "co2"]),
            Link("DAC", ["AC"], ["co2"]),
        ],
    )
    sectors: dict[graph.Key, str] = {
        ("bus", "AC"): "Power",
        ("bus", "H2"): "Hydrogen",
        ("bus", "gas"): "Fuels",
        ("bus", "co2"): "Carbon",
        ("generator", "wind"): "Power",
        ("generator", "solar"): "Power",
        ("generator", "gas well"): "Fuels",
        ("storage", "battery"): "Power",
        ("storage", "H2 store"): "Hydrogen",
        ("link", "electrolysis"): "Hydrogen",
        ("link", "OCGT"): "Power",
        ("link", "DAC"): "Carbon",
    }
    return topology, sectors


def _series(option: dict[str, Any]) -> dict[str, Any]:
    return option["series"][0]


def _drawn_nodes(series: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for n in series["data"] if n["kind"] != FRAME_KIND]


def _inside(node: dict[str, Any], ellipse: dict[str, Any]) -> bool:
    dx = (node["x"] - ellipse["cx"]) / ellipse["rx"]
    dy = (node["y"] - ellipse["cy"]) / ellipse["ry"]
    return dx * dx + dy * dy <= 1.0 + 1e-6


def test_every_node_sits_inside_its_sectors_ellipse_and_ellipses_stay_apart() -> None:
    topology, sectors = _sector_topology()
    drawn, notes = conversion_graph(topology, sectors)
    assert notes == []
    series = _series(drawn.option)
    ellipses = {e["name"]: e for e in series["sectors"]}
    assert list(ellipses) == ["Power", "Hydrogen", "Fuels", "Carbon"]
    nodes = _drawn_nodes(series)
    assert len(nodes) == len(sectors)
    for node in nodes:
        assert node["sector"] == sectors[(node["kind"], node["name"])]
        assert node["colorKey"] == {"dimension": "sector", "value": node["sector"]}
        assert _inside(node, ellipses[node["sector"]])
    names = list(ellipses)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            ea, eb = ellipses[a], ellipses[b]
            # no overlap along the line between the centres (circumscribed radii)
            dx, dy = eb["cx"] - ea["cx"], eb["cy"] - ea["cy"]
            distance = (dx * dx + dy * dy) ** 0.5
            assert distance > (
                graph._radius_along(ea["rx"], ea["ry"], dx, dy)
                + graph._radius_along(eb["rx"], eb["ry"], dx, dy)
            )
    # every edge in the sector of the bus it touches
    by_name = {n["name"]: n for n in nodes}
    for link in series["links"]:
        bus = (
            by_name[link["source"]]
            if by_name[link["source"]]["kind"] == "bus"
            else by_name[link["target"]]
        )
        assert link["colorKey"] == {"dimension": "sector", "value": bus["sector"]}


def test_the_frame_spans_the_ellipses_and_the_fit_fills_the_width() -> None:
    topology, sectors = _sector_topology()
    drawn, _ = conversion_graph(topology, sectors)
    series = _series(drawn.option)
    frame = [n for n in series["data"] if n["kind"] == FRAME_KIND]
    assert len(frame) == 2
    assert all(n["symbolSize"] == 0 and n["silent"] for n in frame)
    left = min(e["cx"] - e["rx"] for e in series["sectors"])
    right = max(e["cx"] + e["rx"] for e in series["sectors"])
    # the frame spans the ellipses, plus room for the sector names at the left and top
    assert (frame[0]["x"], frame[1]["x"]) == (
        round(left - graph._FRAME_PAD_LEFT, 1),
        round(right, 1),
    )
    assert frame[0]["y"] == round(
        min(e["cy"] - e["ry"] for e in series["sectors"]) - graph._FRAME_PAD_TOP, 1
    )
    assert left == 0.0
    assert right == graph._WIDTH


def test_a_lone_node_gets_the_smallest_ellipse_and_unknown_nodes_go_to_other() -> None:
    topology = Topology(buses=["AC"], generators=[("wind", "AC"), ("widget", "AC")])
    sectors: dict[graph.Key, str] = {
        ("bus", "AC"): "Power",
        ("generator", "wind"): "Power",
    }
    drawn, _ = conversion_graph(topology, sectors)
    series = _series(drawn.option)
    other = [n for n in _drawn_nodes(series) if n["name"] == "widget"]
    assert other[0]["sector"] == OTHER
    ellipses = {e["name"]: e for e in series["sectors"]}
    assert list(ellipses) == ["Power", OTHER]
    lone = ellipses[OTHER]
    # the floor radii, stretched by the fit like everything else: still a small ellipse
    assert lone["rx"] < ellipses["Power"]["rx"]
    assert _inside(other[0], lone)


def test_without_sectors_everything_is_other_in_one_ellipse() -> None:
    topology = Topology(buses=["AC"], generators=[("wind", "AC")])
    drawn, _ = conversion_graph(topology)
    series = _series(drawn.option)
    assert [e["name"] for e in series["sectors"]] == [OTHER]
    assert {n["sector"] for n in _drawn_nodes(series)} == {OTHER}


def test_sector_order_is_the_chart_order_then_other_last() -> None:
    assert sector_order(["Other", "Carbon", "Power", "Widgets"]) == [
        "Power",
        "Carbon",
        "Widgets",
        "Other",
    ]
    assert sector_order(SECTORS) == list(SECTORS)


def test_connected_sectors_sit_nearer_than_unconnected_ones() -> None:
    # A and B share many edges, C touches neither
    topology = Topology(
        buses=["a", "b", "c"],
        links=[Link(f"ab{i}", ["a"], ["b"]) for i in range(6)],
        generators=[("cg", "c")],
    )
    sectors: dict[graph.Key, str] = {
        ("bus", "a"): "Power",
        ("bus", "b"): "Hydrogen",
        ("bus", "c"): "Fuels",
        ("generator", "cg"): "Fuels",
        **{("link", f"ab{i}"): "Hydrogen" for i in range(6)},
    }
    drawn, _ = conversion_graph(topology, sectors)
    ellipses = {e["name"]: e for e in _series(drawn.option)["sectors"]}

    def gap(x: str, y: str) -> float:
        ex, ey = ellipses[x], ellipses[y]
        dx, dy = ey["cx"] - ex["cx"], ey["cy"] - ex["cy"]
        return (
            (dx * dx + dy * dy) ** 0.5
            - graph._radius_along(ex["rx"], ex["ry"], dx, dy)
            - graph._radius_along(ey["rx"], ey["ry"], dx, dy)
        )

    assert gap("Power", "Hydrogen") < gap("Power", "Fuels")
    assert gap("Power", "Hydrogen") < gap("Hydrogen", "Fuels")


def _star(leaves: int) -> Topology:
    """One hub with `leaves` generators on it: the crowded case around AC."""
    return Topology(buses=["AC"], generators=[(f"g{i}", "AC") for i in range(leaves)])


def test_leaves_around_a_busy_hub_keep_a_hoverable_distance() -> None:
    drawn, _ = conversion_graph(_star(30))
    nodes = _drawn_nodes(_series(drawn.option))
    points = [(n["x"], n["y"]) for n in nodes]
    nearest = min(
        ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
        for i, a in enumerate(points)
        for b in points[i + 1 :]
    )
    # the push-apart holds `_MIN_SEP` in layout units; the fit to the card
    # width only shrinks it by the layout's own scale
    ellipse = _series(drawn.option)["sectors"][0]
    scale = (2 * ellipse["rx"]) / graph._WIDTH
    assert nearest >= 0.9 * graph._MIN_SEP * min(1.0, scale) / 2


def test_the_layout_is_scaled_alike_both_ways_and_the_card_follows_it() -> None:
    topology, sectors = _sector_topology()
    drawn, _ = conversion_graph(topology, sectors)
    series = _series(drawn.option)
    frame = [n for n in series["data"] if n["kind"] == FRAME_KIND]
    width = frame[1]["x"] - frame[0]["x"]
    height = frame[1]["y"] - frame[0]["y"]
    assert series["preserveAspect"] is True
    drawn_width = graph._WIDTH - 2 * graph._SIDE
    expected = height * drawn_width / width + graph._TOP + graph._BOTTOM
    assert abs(drawn.height - min(max(expected, 240), 960)) <= 1
