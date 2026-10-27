"""Sankeys: weighted edges between named nodes, loops drawn as return arcs.

ECharts lays a sankey out as a DAG, so every loop is cut at its weakest edge.
The cut edge is not lost: it is emitted beside the links as a `returns` entry,
and the client draws it as an arc from the source's right face back to the
target's left face below the diagram (`components/chart/sankey-returns.ts`).
Each node carries its full value, returns included, so the faces keep room
for the arcs and the totals stay exact. A multi-period balance stacks one
titled panel per period (`sankey_panels`), each a sankey series of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.display_names import display_name
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.spec import ChartRenderError

MARGIN = 28
# The room beside the diagram: a source's label sits right of its node and a
# sink's left of it, both inside, so the sides need only a sliver (the client
# widens them where a return arc swings out past a column).
SIDE = 12
_BASE_HEIGHT = 300
_PER_NODE = 12
_FREE_NODES = 10
# Height added per return arc: the lane one arc takes above or below the diagram.
RETURN_LANE = 22
# The row a stacked panel's title takes above it, as the facet panels' titles do.
TITLE_PX = 24
# The narrowest column pitch a sankey is drawn at: the house style's 12 px node
# and a label of about ten letters a line, wrapped onto up to three lines. Nine
# columns fit a 700 px card; a sankey with more asks for `minWidth` and scrolls
# sideways in a narrow card rather than cutting every name to a few letters.
NODE_PX = 12
MIN_PITCH = 80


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


def feedback_arcs(edges: list[Edge]) -> set[tuple[str, str]]:
    """The `(source, target)` pairs that run backwards in a node order with
    few of them: without them `edges` form a DAG.

    The greedy order of Eades, Lin and Smyth: sinks peel off to the end, sources
    to the front, and of the rest the node with the most outflow over inflow
    goes next. Ties go to the order the nodes first appear in `edges`. Where
    every flow weighs the same this cuts loops where they run back (a fuel
    cell into the grid), not wherever the names sort first.
    """
    nodes = list(dict.fromkeys(n for e in edges for n in (e.source, e.target)))
    out: dict[str, set[str]] = {n: set() for n in nodes}
    into: dict[str, set[str]] = {n: set() for n in nodes}
    for e in edges:
        if e.source != e.target:
            out[e.source].add(e.target)
            into[e.target].add(e.source)
    left = dict.fromkeys(nodes)
    head: list[str] = []
    tail: list[str] = []

    def drop(node: str) -> None:
        del left[node]
        for nxt in out[node]:
            into[nxt].discard(node)
        for prev in into[node]:
            out[prev].discard(node)

    while left:
        while sinks := [n for n in left if not out[n]]:
            for n in sinks:
                tail.insert(0, n)
                drop(n)
        while sources := [n for n in left if not into[n]]:
            for n in sources:
                head.append(n)
                drop(n)
        if left:
            pick = max(left, key=lambda n: len(out[n]) - len(into[n]))
            head.append(pick)
            drop(pick)
    position = {n: i for i, n in enumerate(head + tail)}
    return {
        (e.source, e.target) for e in edges if position[e.source] >= position[e.target]
    }


def break_cycles(
    edges: list[Edge], unit: str | None = None
) -> tuple[list[Edge], list[Edge], list[str]]:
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
            f"{display_name(weakest.source)} → {display_name(weakest.target)} "
            f"({format_quantity(weakest.value, unit)}) closes a loop and is "
            "drawn as an arc looping back"
        )
    return kept, returns, notes


def columns(edges: list[Edge]) -> dict[str, int]:
    """Each node's column as ECharts' left alignment places it: one past the
    furthest of the nodes feeding it, a node fed by none in the first.
    `edges` must form a DAG."""
    into: dict[str, list[str]] = {}
    for e in edges:
        into.setdefault(e.target, []).append(e.source)
    column: dict[str, int] = {}

    def place(node: str) -> int:
        if node not in column:
            column[node] = 1 + max((place(s) for s in into.get(node, [])), default=-1)
        return column[node]

    for e in edges:
        place(e.source)
        place(e.target)
    return column


def min_width(edges: list[Edge]) -> int:
    """The width `edges` (a DAG) keep `MIN_PITCH` between their columns at."""
    count = max(columns(edges).values(), default=0) + 1
    return 2 * SIDE + NODE_PX + (count - 1) * MIN_PITCH


def _panel(
    edges: list[Edge],
    node_keys: dict[str, tuple[str, str]],
    unit: str | None,
    members: dict[str, list[str]] | None = None,
) -> tuple[dict[str, Any], int, list[str]]:
    """One sankey series over `edges`, its height, and the notes for the loops
    it broke; the series is placed `MARGIN` inside the top and bottom of a box
    of that height and `SIDE` inside its sides, and carries the `minWidth` its
    columns need. A node that stands for several (`members`, see the
    source's chain merge) lists the others it took in.
    """
    members = members or {}
    kept, returns, notes = break_cycles(edges, unit)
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
            **({"members": members[n]} if members.get(n) else {}),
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

    # Room for the return arcs' lanes: in the height here, and taken off the
    # top or bottom margin by the client, which knows which side each arc runs.
    lanes = RETURN_LANE * len(returns)
    height = clamp_height(
        _BASE_HEIGHT + _PER_NODE * max(0, len(names) - _FREE_NODES) + lanes
    )
    series: dict[str, Any] = {
        "type": "sankey",
        "left": SIDE,
        "right": SIDE,
        "top": MARGIN,
        "bottom": MARGIN,
        "nodeAlign": "justify",
        "draggable": False,
        "data": data,
        "links": [link(e) for e in sorted(kept, key=by_size)],
        "emphasis": {"focus": "adjacency"},
        "label": {"overflow": "truncate", "width": 150},
        "minWidth": min_width(kept),
    }
    if returns:
        series["returns"] = [link(e) for e in sorted(returns, key=by_size)]
    return series, height, notes


# The client letters the hover: the node or both ends of a link by their
# display names, the amount in the spec's unit with its prefix moved.
_TOOLTIP: dict[str, Any] = {"trigger": "item"}


def sankey(
    edges: list[Edge],
    node_keys: dict[str, tuple[str, str]],
    unit: str | None,
    members: dict[str, list[str]] | None = None,
) -> tuple[Drawn, list[str]]:
    """A sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's colorKey as `(dimension, value)`; a node
    named apart from its carrier (`gas supply`) keeps the raw id as value.
    Every node and link carries `colorKey` and its name as `name`; a link's
    colorKey is its carrier. Nodes sit in the order they first appear in the
    edges and carry their full value, returns included. The series' `returns`
    list the cut loop edges for the client to draw as arcs, with a lane of
    `RETURN_LANE` px reserved under the diagram for each. The option's
    `minWidth` keeps `MIN_PITCH` between the columns.
    """
    series, height, notes = _panel(edges, node_keys, unit, members)
    option = {
        "tooltip": dict(_TOOLTIP),
        "series": [series],
        "minWidth": series.pop("minWidth"),
    }
    return Drawn(option, height), notes


Panel = tuple[str, list[Edge], dict[str, tuple[str, str]], dict[str, list[str]]]


def sankey_panels(panels: list[Panel], unit: str | None) -> tuple[Drawn, list[str]]:
    """One sankey per `(title, edges, node_keys, members)` panel, stacked top to bottom
    under a title row each, with the loop notes prefixed by the panel's title.

    Each panel is as tall as `sankey` would draw it alone; the chart is as
    tall as all of them, past the usual clamp, since a period cannot be
    squeezed. A series is placed by `top` and `bottom`, and carries
    `panelBottom`, the canvas y of its panel's floor, so the client's return
    arcs stay inside their own panel. Titles carry a `labelKey` on the
    `period` dimension, like facet panel titles.
    """
    series_list: list[tuple[dict[str, Any], int]] = []
    titles: list[dict[str, Any]] = []
    notes: list[str] = []
    offset = 0
    widths: list[int] = []
    for title, edges, node_keys, members in panels:
        series, height, loop_notes = _panel(edges, node_keys, unit, members)
        widths.append(series.pop("minWidth"))
        notes.extend(f"{title}: {n}" for n in loop_notes)
        titles.append(
            {
                "text": title,
                "labelKey": {"dimension": "period", "value": title},
                "left": SIDE,
                "top": offset,
            }
        )
        floor = offset + TITLE_PX + height
        series["top"] = offset + TITLE_PX + MARGIN
        series["panelBottom"] = floor
        series_list.append((series, floor))
        offset = floor
    for series, floor in series_list:
        series["bottom"] = offset - floor + MARGIN
    option: dict[str, Any] = {
        "title": titles,
        "tooltip": dict(_TOOLTIP),
        "series": [series for series, _ in series_list],
        "minWidth": max(widths),
    }
    return Drawn(option, offset), notes
