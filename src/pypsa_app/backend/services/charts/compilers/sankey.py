"""Sankeys: weighted edges between named nodes, loops broken at their weakest edge."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.spec import ChartRenderError

NODE_GAP = 10
NODE_WIDTH = 14
MARGIN = 12
_BASE_HEIGHT = 300
_PER_NODE = 12
_FREE_NODES = 10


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
    """`edges` without the weakest edge of every loop, and a note per edge.

    Ties go to the edge names, so a summation order never decides.
    """
    kept = list(edges)
    notes: list[str] = []
    while (cycle := find_cycle(kept)) is not None:
        weakest = min(cycle, key=lambda e: (e.value, e.source, e.target))
        kept.remove(weakest)
        notes.append(
            f"loop broken: {weakest.source} -> {weakest.target} "
            f"({weakest.value:g}) left out"
        )
    return kept, notes


def sankey(
    edges: list[Edge], node_dimension: dict[str, str], unit: str | None
) -> tuple[Drawn, list[str]]:
    """A sankey over `edges`, with the notes for the loops it broke.

    `node_dimension` names each node's colorKey dimension. Every node and link
    carries `colorKey` and its raw id as `name`; a link's colorKey is its
    carrier. Nodes sit in the order they first appear in the edges.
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
        {"name": n, "colorKey": color_key(node_dimension[n], n)} for n in names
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
                "right": 120,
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
