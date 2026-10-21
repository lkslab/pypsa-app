"""The `conversion_sankey` source: what converts into what, as a flow diagram.

The conversion graph's topology drawn as a sankey: generators feed their bus
carriers, links draw from their input bus carriers and feed their outputs,
storage and loads hang off the bus carrier they sit on. No engine call and no
numbers: every flow is one unit wide, so a node is as tall as it has
connections, and the nodes sit in columns by how many conversions lie between
them and the supply. Each node and flow carries two colorKeys, its carrier
and its sector (the conversion graph's: the record's classification, else the
name rules, else its bus), and the client flips between them; `color_by`
picks the one it opens in.

A diagram of uniform flows has no weakest edge to cut a loop at, and a pipe
per loop under it buries the structure. So a bus carrier that only charges
and discharges against one other (a battery, a water tank) is drawn as that
bus carrier's storage, and a flow that still runs back (a fuel cell into the
grid) ends in a repeat of its target, marked `RETURN_MARK`, where it lands.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast

from pypsa_app.backend.schemas.charts import (
    MIN_HEIGHT,
    ChartData,
    ChartSpec,
    ConversionSankeyQuery,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.compilers.sankey import (
    MARGIN,
    Edge,
    feedback_arcs,
    sankey,
)
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.sectors import OTHER, sector_rank
from pypsa_app.backend.services.charts.sources.conversion_graph import (
    node_sectors,
    sector_notes,
    topology,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.graph import Key, Topology

# The colourings a reader flips between, the first the default.
COLORINGS: Final = ("carrier", "sector")
# What a node says it is when its carrier names a bus carrier or another kind.
_SUFFIX: Final = {
    "generator": "supply",
    "storage": "storage",
    "load": "load",
    "link": "conversion",
}
# After the name of a node a flow runs back into, on its repeat.
RETURN_MARK: Final = " ↩"
# A flow's width in px, and the gap the house style leaves between two nodes
# of a column (`house-style.ts`): the height is what the fullest column needs.
_FLOW_PX = 8
_NODE_GAP = 12
_MAX_FLOW_HEIGHT = 2400
# The width a column takes at the least, room for its node and a label beside
# it; a diagram wider than its card scrolls sideways rather than squeeze them.
_COLUMN_PX = 110
# Storage buses named in the note before "and n more".
_LISTED = 6


@dataclass(frozen=True)
class Flow:
    """One unit flow between two nodes: `carrier` the component it belongs
    to, `bus` the node whose sector colours it."""

    source: Key
    target: Key
    carrier: str
    bus: Key


def storage_buses(found: Topology) -> dict[str, str]:
    """Each bus carrier that is only another's storage, and that other.

    A bus carrier with a store and no generator or load whose links all run
    to and from one other bus carrier, at least one each way: the battery bus
    between its charger and discharger, a water tank's bus between the heat it
    takes and returns. A bus only fed (electrolysis into a hydrogen store) is
    a destination, not storage.
    """
    fed = {b for _, b in found.generators} | {b for _, b in found.loads}
    stored = {b for _, b in found.storage}
    partners: dict[str, set[str]] = {}
    charged = {b for link in found.links for b in link.outputs}
    discharged = {b for link in found.links for b in link.inputs}
    for link in found.links:
        buses = {*link.inputs, *link.outputs}
        for bus in buses:
            partners.setdefault(bus, set()).update(buses - {bus})
    return {
        bus: next(iter(others))
        for bus, others in partners.items()
        if bus in stored
        and bus not in fed
        and len(others) == 1
        and bus in charged
        and bus in discharged
    }


def flows(found: Topology) -> list[Flow]:
    """Every flow of `found`, supply first, then conversions, storage and loads.

    A link whose only output is the bus carrier it is named after is a pass-
    through (`gas for industry`): its inputs flow straight into that bus. A
    storage bus (`storage_buses`) hangs off the bus carrier it serves, its
    links and stores folded into it.
    """
    folded = storage_buses(found)
    out: list[Flow] = [
        Flow(("generator", c), ("bus", b), c, ("bus", b)) for c, b in found.generators
    ]
    for link in found.links:
        if any(b in folded for b in (*link.inputs, *link.outputs)):
            continue
        inputs = list(dict.fromkeys(link.inputs))
        outputs = list(dict.fromkeys(link.outputs))
        if outputs == [link.carrier]:
            target: Key = ("bus", link.carrier)
            out += [
                Flow(("bus", b), target, link.carrier, ("bus", b))
                for b in inputs
                if b != link.carrier
            ]
            continue
        node: Key = ("link", link.carrier)
        out += [Flow(("bus", b), node, link.carrier, ("bus", b)) for b in inputs]
        out += [Flow(node, ("bus", b), link.carrier, ("bus", b)) for b in outputs]
    out += [
        Flow(("bus", served), ("bus", bus), bus, ("bus", served))
        for bus, served in folded.items()
    ]
    out += [
        Flow(("bus", b), ("storage", c), c, ("bus", b))
        for c, b in found.storage
        if b not in folded
    ]
    out += [Flow(("bus", b), ("load", c), c, ("bus", b)) for c, b in found.loads]
    return out


def node_names(keys: Sequence[Key]) -> dict[Key, str]:
    """A unique name per node: a bus its carrier, any other node its carrier,
    with what it is said after it where a bus carrier or another kind shares
    the carrier (`gas supply`, `battery storage`, `AC load`)."""
    kinds_of: dict[str, set[str]] = {}
    for kind, carrier in keys:
        kinds_of.setdefault(carrier, set()).add(kind)
    return {
        (kind, carrier): carrier
        if kind == "bus" or kinds_of[carrier] == {kind}
        else f"{carrier} {_SUFFIX[kind]}"
        for kind, carrier in keys
    }


def _ordered(drawn: list[Flow], sectors: dict[Key, str]) -> list[Flow]:
    """`drawn` grouped by the sector of the bus each flow touches, in the
    sector order, so ECharts starts every column sector by sector."""
    return sorted(drawn, key=lambda f: sector_rank(sectors.get(f.bus, OTHER)))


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


def _height(edges: list[Edge], column: dict[str, int]) -> int:
    """The px the fullest column needs at `_FLOW_PX` a flow, with the margins."""
    flow_in: dict[str, float] = {}
    flow_out: dict[str, float] = {}
    for e in edges:
        flow_out[e.source] = flow_out.get(e.source, 0.0) + e.value
        flow_in[e.target] = flow_in.get(e.target, 0.0) + e.value
    load: dict[int, tuple[float, int]] = {}
    for node, col in column.items():
        value = max(flow_in.get(node, 0.0), flow_out.get(node, 0.0))
        total, count = load.get(col, (0.0, 0))
        load[col] = (total + value, count + 1)
    fullest = max(
        total * _FLOW_PX + (count - 1) * _NODE_GAP for total, count in load.values()
    )
    return int(min(_MAX_FLOW_HEIGHT, max(MIN_HEIGHT, fullest + 2 * MARGIN)))


def _colour_keys(name_key: dict[str, str], sector: str) -> dict[str, dict[str, str]]:
    return {"carrier": name_key, "sector": color_key("sector", sector)}


def _storage_note(folded: dict[str, str]) -> list[str]:
    if not folded:
        return []
    listed = sorted(folded)
    more = len(listed) - _LISTED
    shown = ", ".join(listed[:_LISTED]) + (f" and {more} more" if more > 0 else "")
    return [
        (
            f"{len(listed)} storage bus carriers drawn as the storage of the "
            f"bus carrier they charge from: {shown}"
        )
    ]


class ConversionSankeySource:
    """Carrier topology of one network as a uniform-width sankey."""

    name: Final = "conversion_sankey"
    description = (
        "What converts into what in one network as a sankey: supply into bus "
        "carriers, through the conversion links, out to storage and demand. "
        "Structure only, every flow one width. color_by opens it coloured by "
        "carrier or by sector; the reader can flip it."
    )
    query_model = ConversionSankeyQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],  # noqa: ARG002
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Read the topology, lay its flows out one unit each and compile them."""
        params = cast("ConversionSankeyQuery", query)  # parse_definition validated it
        profile = record_profile(records[0])
        found, notes = topology(records[0])
        sectors = node_sectors(found, profile)
        drawn = _ordered(flows(found), sectors)
        if not drawn:
            msg = (
                "nothing to draw: no generator, storage, load or link names a "
                "bus carrier"
            )
            raise ChartRenderError(msg)
        keys = list(dict.fromkeys(k for f in drawn for k in (f.source, f.target)))
        names = node_names(keys)
        key_of = {names[k]: k for k in keys}
        # a flow that runs back ends in a repeat of its target, so no loop is left
        back = feedback_arcs(
            [Edge(names[f.source], names[f.target], 1.0, f.carrier) for f in drawn]
        )
        edges: list[Edge] = []
        for f in drawn:
            source, target = names[f.source], names[f.target]
            if (source, target) in back:
                target += RETURN_MARK
                key_of[target] = f.target
            edges.append(Edge(source, target, 1.0, f.carrier))
        back_notes = (
            [
                (
                    f"{len(back)} flows that run back against the diagram end "
                    f"in a repeat of the node they feed, marked{RETURN_MARK}"
                )
            ]
            if back
            else []
        )

        def name_key(name: str) -> tuple[str, str]:
            kind, carrier = key_of[name]
            return ("bus_carrier", carrier) if kind == "bus" else ("carrier", carrier)

        compiled, _ = sankey(edges, {name: name_key(name) for name in key_of}, None)
        option = compiled.option
        [series] = option["series"]
        column = columns(edges)
        last = max(column.values())
        flow_of = {(e.source, e.target): f for e, f in zip(edges, drawn, strict=True)}
        for node in series["data"]:
            node["nameKey"] = node["colorKey"]
            node["colorKeys"] = _colour_keys(
                node["colorKey"], sectors[key_of[node["name"]]]
            )
            # only the last column labels to its left, inside the diagram
            if column[node["name"]] < last:
                node.pop("label", None)
        for link in series["links"]:
            flow = flow_of[(link["source"], link["target"])]
            link["colorKeys"] = _colour_keys(link["colorKey"], sectors[flow.bus])
        _colour(series, params.color_by)
        series["nodeAlign"] = "left"
        series["amounts"] = False
        option["tooltip"] = {"trigger": "item", "formatter": "{b}"}
        option["minWidth"] = 2 * MARGIN + (last + 1) * _COLUMN_PX
        option["colorings"] = list(COLORINGS)
        option["coloring"] = params.color_by
        return ChartSpec(
            source=self.name,
            form=form,
            option=option,
            height=_height(edges, column),
            notes=[
                *notes,
                *_storage_note(storage_buses(found)),
                *back_notes,
                *sector_notes(profile),
            ],
            carriers=carrier_styles(records, {k[1] for k in keys}),
            data=ChartData(
                columns=["source", "target", "carrier", "sector"],
                rows=[
                    [names[f.source], names[f.target], f.carrier, sectors[f.bus]]
                    for f in drawn
                ],
            ),
        )


def _colour(series: dict[str, Any], coloring: str) -> None:
    """Sets every node's and flow's `colorKey` to its `coloring` one."""
    for item in [*series["data"], *series["links"]]:
        item["colorKey"] = item["colorKeys"][coloring]


SOURCE = ConversionSankeySource()
