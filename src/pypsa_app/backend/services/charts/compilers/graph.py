"""The conversion graph: bus carriers as hubs, components drawn between them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.spec import ChartRenderError

MAX_NODES = 400
_SYMBOL: dict[str, tuple[str, int]] = {
    "bus": ("circle", 22),
    "link": ("diamond", 14),
    "generator": ("triangle", 12),
    "storage": ("roundRect", 12),
}
_SIDE_PORT_LENGTH = 2.0
_COMPONENT_GAP = 0.35
_WIDTH = 690
_TOP = 8
_BOTTOM = 8
_LABEL_FLIP = 0.8
_BASE_HEIGHT = 400
_PER_NODE = 3.2

Key = tuple[str, str]
Edge = tuple[Key, Key, str, float]


@dataclass(frozen=True)
class Link:
    """A link carrier: the bus carriers it draws from and the ones it feeds."""

    carrier: str
    inputs: list[str]
    outputs: list[str]


@dataclass
class Topology:
    """The carrier-level structure of a network.

    `buses` are the bus carriers (the hubs); `generators` and `storage` pair a
    carrier with the bus carrier it attaches to.
    """

    buses: list[str]
    generators: list[tuple[str, str]] = field(default_factory=list)
    storage: list[tuple[str, str]] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)


def _nodes(topology: Topology) -> list[Key]:
    """Hubs first, then links, generators and storage, each kind once per carrier."""
    buses = list(dict.fromkeys(topology.buses))
    wanted = [
        *(b for _, b in topology.generators),
        *(b for _, b in topology.storage),
        *(b for link in topology.links for b in (*link.inputs, *link.outputs)),
    ]
    buses += [b for b in dict.fromkeys(wanted) if b not in buses]
    keys: list[Key] = [("bus", b) for b in buses]
    keys += [("link", link.carrier) for link in topology.links]
    keys += [("generator", c) for c, _ in topology.generators]
    keys += [("storage", c) for c, _ in topology.storage]
    return list(dict.fromkeys(keys))


def _edges(topology: Topology) -> list[Edge]:
    """`(source, target, bus carrier, layout length)` per edge, in draw order."""
    edges: list[Edge] = [
        (("generator", c), ("bus", b), b, 1.0) for c, b in topology.generators
    ]
    for c, b in topology.storage:
        edges.append((("bus", b), ("storage", c), b, 1.0))
        edges.append((("storage", c), ("bus", b), b, 1.0))
    for link in topology.links:
        node: Key = ("link", link.carrier)
        for i, bus in enumerate(dict.fromkeys(link.inputs)):
            edges.append(
                (("bus", bus), node, bus, 1.0 if i == 0 else _SIDE_PORT_LENGTH)
            )
        for i, bus in enumerate(dict.fromkeys(link.outputs)):
            edges.append(
                (node, ("bus", bus), bus, 1.0 if i == 0 else _SIDE_PORT_LENGTH)
            )
    return edges


def _names(keys: list[Key]) -> dict[Key, str]:
    """The carrier, qualified by kind where two kinds share it.

    A pypsa-eur store often carries its bus's name; the bus keeps the plain
    name and the others say what they are, so every node name is unique.
    """
    kinds_of: dict[str, set[str]] = {}
    for kind, carrier in keys:
        kinds_of.setdefault(carrier, set()).add(kind)
    return {
        (kind, carrier): carrier
        if kind == "bus" or kinds_of[carrier] == {kind}
        else f"{carrier} ({kind})"
        for kind, carrier in keys
    }


def _positions(
    keys: list[Key], edges: list[Edge], *, aspect: float
) -> dict[Key, tuple[float, float]]:
    """Kamada-Kawai per connected component, components side by side.

    Scaled to `_WIDTH` across and stretched to the card's aspect, so the view
    fills the card instead of a square in its middle.
    """
    graph: Any = nx.Graph()
    graph.add_nodes_from(keys)
    for source, target, _, length in edges:
        previous = graph.get_edge_data(source, target, {}).get("length")
        graph.add_edge(source, target, length=min(length, previous or length))
    positions: dict[Key, tuple[float, float]] = {}
    offset = 0.0
    components = sorted(
        nx.connected_components(graph), key=lambda c: (-len(c), sorted(c))
    )
    for component in components:
        if len(component) == 1:
            positions[next(iter(component))] = (offset, 0.0)
            offset += _COMPONENT_GAP
            continue
        placed = nx.kamada_kawai_layout(graph.subgraph(component), weight="length")
        xs = [float(p[0]) for p in placed.values()]
        left = min(xs)
        for key, point in placed.items():
            positions[key] = (float(point[0]) - left + offset, float(point[1]))
        offset += (max(xs) - left) + _COMPONENT_GAP
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    width = (max(xs) - min(xs)) or 1.0
    height = (max(ys) - min(ys)) or 1.0
    scale_x = _WIDTH / width
    scale_y = (_WIDTH / aspect) / height
    return {
        key: (round((x - min(xs)) * scale_x, 1), round((y - min(ys)) * scale_y, 1))
        for key, (x, y) in positions.items()
    }


def _capped(keys: list[Key], edges: list[Edge]) -> tuple[list[Key], list[Edge]]:
    """The first `MAX_NODES` nodes (hubs first) and the edges between them."""
    if len(keys) <= MAX_NODES:
        return keys, edges
    kept = keys[:MAX_NODES]
    present = set(kept)
    return kept, [e for e in edges if e[0] in present and e[1] in present]


def conversion_graph(topology: Topology) -> tuple[Drawn, list[str]]:
    """The graph of `topology`, and the notes for what it left out.

    Bus carriers are the hubs; a link, generator or storage carrier sits
    between them. A graph past `MAX_NODES` keeps every hub it can, then links,
    generators and storage in that order, and says how many nodes it dropped.
    Hubs carry `colorKey` on the bus-carrier dimension, every other node on the
    carrier dimension, and every edge the bus carrier it touches.
    """
    keys = _nodes(topology)
    edges = _edges(topology)
    if not edges:
        msg = "nothing to draw: no generator, storage or link names a bus carrier"
        raise ChartRenderError(msg)
    total = len(keys)
    keys, edges = _capped(keys, edges)
    notes = (
        [
            (
                f"{total - len(keys)} of {total} nodes left out: "
                f"the graph shows at most {MAX_NODES}"
            )
        ]
        if total > len(keys)
        else []
    )
    height = clamp_height(_BASE_HEIGHT + _PER_NODE * len(keys))
    positions = _positions(keys, edges, aspect=_WIDTH / (height - _TOP - _BOTTOM))
    names = _names(keys)
    items: list[dict[str, Any]] = []
    for key in keys:
        kind, carrier = key
        symbol, size = _SYMBOL[kind]
        x, y = positions[key]
        item: dict[str, Any] = {
            "name": names[key],
            "kind": kind,
            "colorKey": color_key(
                "bus_carrier" if kind == "bus" else "carrier", carrier
            ),
            "x": x,
            "y": y,
            "symbol": symbol,
            "symbolSize": size,
        }
        label: dict[str, Any] = {}
        if kind == "bus":
            label = {"fontSize": 12, "fontWeight": "bold"}
        if x > _LABEL_FLIP * _WIDTH:
            label["position"] = "left"
        if label:
            item["label"] = label
        items.append(item)
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}"},
        "series": [
            {
                "type": "graph",
                "name": "conversions",
                "layout": "none",
                "roam": True,
                "scaleLimit": {"min": 0.6, "max": 4},
                "top": _TOP,
                "left": 8,
                "right": 8,
                "bottom": _BOTTOM,
                "data": items,
                "links": [
                    {
                        "source": names[source],
                        "target": names[target],
                        "colorKey": color_key("bus_carrier", bus),
                    }
                    for source, target, bus, _ in edges
                ],
                "label": {"show": True, "position": "right", "fontSize": 10},
                "labelLayout": {"hideOverlap": True},
                "lineStyle": {"curveness": 0.25, "opacity": 0.75, "width": 1.5},
                "edgeSymbol": ["none", "arrow"],
                "edgeSymbolSize": 6,
                "emphasis": {"focus": "adjacency", "lineStyle": {"width": 3}},
            }
        ],
    }
    return Drawn(option, height), notes
