"""Sankeys: weighted edges between named nodes, loops ended in a `back to` leaf."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.spec import ChartRenderError

NODE_GAP = 10
NODE_WIDTH = 14
MARGIN = 28
_BASE_HEIGHT = 300
_PER_NODE = 12
_FREE_NODES = 10
BACK_TO = "back to "


@dataclass(frozen=True)
class Edge:
    """A flow from `source` to `target`, coloured by `carrier`."""

    source: str
    target: str
    value: float
    carrier: str


def find_cycle(edges: list[Edge]) -> list[Edge] | None:
    """One directed cycle of `edges`, None when they form a DAG."""
    out: dict[str, list[Edge]] = {}
    for edge in edges:
        out.setdefault(edge.source, []).append(edge)
    state: dict[str, int] = {}
    path: list[Edge] = []
    nodes: list[str] = []

    def visit(node: str) -> list[Edge] | None:
        state[node] = 1
        nodes.append(node)
        for edge in out.get(node, []):
            nxt = edge.target
            if state.get(nxt, 0) == 1:
                return [*path[nodes.index(nxt) :], edge]
            if state.get(nxt, 0) == 0:
                path.append(edge)
                if (found := visit(nxt)) is not None:
                    return found
                path.pop()
        nodes.pop()
        state[node] = 2
        return None

    for node in list(out):
        if state.get(node, 0) == 0 and (found := visit(node)) is not None:
            return found
    return None


def break_cycles(edges: list[Edge]) -> tuple[list[Edge], list[str]]:
    """`edges` with every loop broken at its weakest edge, and a note per loop.

    The weakest edge `a -> b` is redirected to a leaf `back to b`, so its flow
    stays drawn and every total stays exact. Ties go to the edge names, so a
    summation order never decides.
    """
    kept = list(edges)
    notes: list[str] = []
    while (cycle := find_cycle(kept)) is not None:
        weakest = min(cycle, key=lambda e: (e.value, e.source, e.target))
        back = f"{BACK_TO}{weakest.target}"
        kept.remove(weakest)
        twin = next(
            (
                e
                for e in kept
                if (e.source, e.target, e.carrier)
                == (weakest.source, back, weakest.carrier)
            ),
            None,
        )
        if twin is None:
            kept.append(Edge(weakest.source, back, weakest.value, weakest.carrier))
        else:
            kept[kept.index(twin)] = Edge(
                twin.source, back, twin.value + weakest.value, twin.carrier
            )
        notes.append(
            f"loop broken at {weakest.source} -> {weakest.target} "
            f"({weakest.value:g}), drawn as {back!r}"
        )
    return kept, notes


def _key_of(name: str, node_keys: dict[str, tuple[str, str]]) -> tuple[str, str]:
    if name in node_keys:
        return node_keys[name]
    return node_keys[name.removeprefix(BACK_TO)]


def sankey(
    edges: list[Edge], node_keys: dict[str, tuple[str, str]], unit: str | None
) -> tuple[Drawn, list[str]]:
    """A sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's colorKey as `(dimension, value)`; a node
    named apart from its carrier (`gas supply`) keeps the raw id as value, and
    a `back to X` leaf takes the key of `X`. Every node and link carries
    `colorKey` and its name as `name`; a link's colorKey is its carrier. Nodes
    sit in the order they first appear in the edges.
    """
    kept, notes = break_cycles(edges)
    if not kept:
        msg = "no flow is left to draw"
        raise ChartRenderError(msg)
    names: list[str] = []
    for edge in kept:
        for name in (edge.source, edge.target):
            if name not in names:
                names.append(name)
    data: list[dict[str, Any]] = [
        {"name": n, "colorKey": color_key(*_key_of(n, node_keys))} for n in names
    ]
    links = [
        {
            "source": e.source,
            "target": e.target,
            "value": e.value,
            "colorKey": color_key("carrier", e.carrier),
        }
        for e in sorted(kept, key=lambda e: (-e.value, e.source, e.target))
    ]
    suffix = f" {unit}" if unit else ""
    height = clamp_height(_BASE_HEIGHT + _PER_NODE * max(0, len(names) - _FREE_NODES))
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}: {c}" + suffix},
        "series": [
            {
                "type": "sankey",
                "left": MARGIN,
                "right": 140,
                "top": MARGIN,
                "bottom": MARGIN,
                "nodeAlign": "justify",
                "nodeWidth": NODE_WIDTH,
                "nodeGap": NODE_GAP,
                "draggable": False,
                "data": data,
                "links": links,
                "emphasis": {"focus": "adjacency"},
                "lineStyle": {"curveness": 0.5, "opacity": 0.5},
                "label": {"fontSize": 11, "overflow": "truncate", "width": 120},
            }
        ],
    }
    return Drawn(option, height), notes
