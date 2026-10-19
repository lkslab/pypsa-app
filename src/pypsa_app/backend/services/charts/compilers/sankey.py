"""Sankeys: weighted edges between named nodes, loops drawn as return arcs.

ECharts lays a sankey out as a DAG, so every loop is cut at its weakest edge.
The cut edge is not lost: it is emitted beside the links as a `returns` entry,
and the client draws it as an arc from the source's right face back to the
target's left face below the diagram (`components/chart/sankey-returns.ts`).
Each node carries its full value, returns included, so the faces keep room
for the arcs and the totals stay exact.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.spec import ChartRenderError

MARGIN = 28
_BASE_HEIGHT = 300
_PER_NODE = 12
_FREE_NODES = 10
# Height added per return arc: the lane one arc takes above or below the diagram.
RETURN_LANE = 22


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


def break_cycles(edges: list[Edge]) -> tuple[list[Edge], list[Edge], list[str]]:
    """`edges` with every loop cut at its weakest edge, the cut edges as the
    return arcs to draw, and a note per loop.

    The weakest edge `a -> b` leaves the DAG and comes back as a return, so its
    flow stays drawn and every total stays exact; two cuts of the same carrier
    between the same nodes merge. Ties go to the edge names, so a summation
    order never decides.
    """
    kept = list(edges)
    returns: list[Edge] = []
    notes: list[str] = []
    while (cycle := find_cycle(kept)) is not None:
        weakest = min(cycle, key=lambda e: (e.value, e.source, e.target))
        kept.remove(weakest)
        twin = next(
            (
                r
                for r in returns
                if (r.source, r.target, r.carrier)
                == (weakest.source, weakest.target, weakest.carrier)
            ),
            None,
        )
        if twin is None:
            returns.append(weakest)
        else:
            returns[returns.index(twin)] = Edge(
                twin.source, twin.target, twin.value + weakest.value, twin.carrier
            )
        notes.append(
            f"loop at {weakest.source} -> {weakest.target} ({weakest.value:g}) "
            "drawn as a return arc"
        )
    return kept, returns, notes


def sankey(
    edges: list[Edge], node_keys: dict[str, tuple[str, str]], unit: str | None
) -> tuple[Drawn, list[str]]:
    """A sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's colorKey as `(dimension, value)`; a node
    named apart from its carrier (`gas supply`) keeps the raw id as value.
    Every node and link carries `colorKey` and its name as `name`; a link's
    colorKey is its carrier. Nodes sit in the order they first appear in the
    edges and carry their full value, returns included. The series' `returns`
    list the cut loop edges for the client to draw as arcs, with a lane of
    `RETURN_LANE` px reserved under the diagram for each.
    """
    kept, returns, notes = break_cycles(edges)
    if not kept:
        msg = "no flow is left to draw"
        raise ChartRenderError(msg)
    names: list[str] = []
    for edge in kept:
        for name in (edge.source, edge.target):
            if name not in names:
                names.append(name)
    flow_in: dict[str, float] = dict.fromkeys(names, 0.0)
    flow_out: dict[str, float] = dict.fromkeys(names, 0.0)
    for edge in (*kept, *returns):
        flow_out[edge.source] += edge.value
        flow_in[edge.target] += edge.value
    # A node nothing flows on from sits in the last column: its label goes to
    # its left, inside the diagram, so the right margin holds no text.
    sinks = set(names) - {e.source for e in kept}
    data: list[dict[str, Any]] = [
        {
            "name": n,
            "value": max(flow_in[n], flow_out[n]),
            "colorKey": color_key(*node_keys[n]),
            **({"label": {"position": "left"}} if n in sinks else {}),
        }
        for n in names
    ]

    def link(e: Edge) -> dict[str, Any]:
        return {
            "source": e.source,
            "target": e.target,
            "value": e.value,
            "colorKey": color_key("carrier", e.carrier),
        }

    def by_size(e: Edge) -> tuple[float, str, str]:
        return (-e.value, e.source, e.target)

    suffix = f" {unit}" if unit else ""
    # Room for the return arcs' lanes: in the height here, and taken off the
    # top or bottom margin by the client, which knows which side each arc runs.
    lanes = RETURN_LANE * len(returns)
    height = clamp_height(
        _BASE_HEIGHT + _PER_NODE * max(0, len(names) - _FREE_NODES) + lanes
    )
    series: dict[str, Any] = {
        "type": "sankey",
        "left": MARGIN,
        "right": MARGIN,
        "top": MARGIN,
        "bottom": MARGIN,
        "nodeAlign": "justify",
        "draggable": False,
        "data": data,
        "links": [link(e) for e in sorted(kept, key=by_size)],
        "emphasis": {"focus": "adjacency"},
        "label": {"overflow": "truncate", "width": 150},
    }
    if returns:
        series["returns"] = [link(e) for e in sorted(returns, key=by_size)]
    option: dict[str, Any] = {
        "tooltip": {"trigger": "item", "formatter": "{b}: {c}" + suffix},
        "series": [series],
    }
    return Drawn(option, height), notes
