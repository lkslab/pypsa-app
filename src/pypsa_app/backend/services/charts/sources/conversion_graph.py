"""The `conversion_graph` source: what converts into what, by carrier.

Pure topology from the record's connection views, no engine call. A link carrier
touching a single bus carrier is transmission and left out (noted). Bus carriers
are the hubs; a link, generator or storage carrier sits between them, placed by
a kamada-kawai layout per connected component, or per sector when the graph
spans several (`sector_layout`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

import networkx as nx
import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    ConversionGraphChart,
    GraphData,
    GraphEdge,
    GraphNode,
    GraphSector,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.lint import graph_lint
from pypsa_app.backend.services.charts.notes import carrier_ref
from pypsa_app.backend.services.charts.sectors import (
    OTHER,
    member_sector,
    sector_of,
)
from pypsa_app.backend.services.charts.sources.sector_layout import (
    layout,
    stable_subgraph,
    weighted_graph,
)
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.charts.bind import Bound

_EFFICIENCIES = ("efficiency", "efficiency2", "efficiency3", "efficiency4")
_MIN_BUS_CARRIERS = 2
_MIN_SECTORS = 2
_ATTACHED = ("Generator", "Store", "StorageUnit")

MAX_NODES = 400
_SIDE_PORT_LENGTH = 2.0
_COMPONENT_GAP = 0.35

Kind = Literal["bus", "link", "generator", "storage"]
Key = tuple[Kind, str]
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


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value not in {"", "-"}


class _Record(NamedTuple):
    """The one read of a record's topology: statics and connections, once."""

    buses: pd.DataFrame | None
    statics: dict[str, pd.DataFrame]
    connections: dict[str, pd.DataFrame]
    negative: set[tuple[str, str]]


def _read(record: Path) -> _Record:
    """Everything `topology` needs, in one session."""
    statics: dict[str, pd.DataFrame] = {}
    connections: dict[str, pd.DataFrame] = {}
    negative: set[tuple[str, str]] = set()
    with open_record(record) as reader:
        for component in ("Bus", *_ATTACHED, "Link"):
            if component not in reader.components:
                continue
            statics[component] = reader.static(component)
            if component in reader.connected:
                connections[component] = reader.connections(component)
        if "Link" in reader.components:
            for attribute in _EFFICIENCIES:
                frame = reader.port_attribute("Link", attribute)
                low = frame[frame["value"] < 0]
                negative |= {
                    (str(n), str(b))
                    for n, b in zip(low["name"], low["bus"], strict=True)
                }
    return _Record(statics.pop("Bus", None), statics, connections, negative)


def _attached(
    rec: _Record, component: str, carrier_of_bus: dict[str, str]
) -> dict[str, str]:
    """Each carrier of a one-port component and the bus carrier most of it sits on."""
    conns = rec.connections.get(component)
    statics = rec.statics.get(component)
    if conns is None or statics is None or "carrier" not in statics.columns:
        return {}
    merged = conns[conns["role"] == "attached"].merge(
        statics[["name", "carrier"]], on="name", how="left"
    )
    merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
    merged = merged[
        merged["carrier"].map(_is_name) & merged["bus_carrier"].map(_is_name)
    ]
    return {
        str(carrier): str(group["bus_carrier"].mode().iloc[0])
        for carrier, group in merged.groupby("carrier")
    }


def _links(
    rec: _Record, carrier_of_bus: dict[str, str]
) -> tuple[list[Link], list[str]]:
    conns = rec.connections.get("Link")
    statics = rec.statics.get("Link")
    if conns is None or statics is None or "carrier" not in statics.columns:
        return [], []
    merged = conns.merge(statics[["name", "carrier"]], on="name", how="left")
    merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
    named = merged["carrier"].map(_is_name)
    merged = merged.assign(labelled=merged["bus_carrier"].map(_is_name))
    # a link carrier with a port on an unlabelled bus is a conversion we can't place
    unlabelled = {str(c) for c in merged.loc[named & ~merged["labelled"], "carrier"]}
    merged = merged[named & merged["labelled"]]
    inputs: dict[str, set[str]] = {}
    outputs: dict[str, set[str]] = {}
    for row in merged.itertuples(index=False):
        is_input = row.role == "input" or (str(row.name), str(row.bus)) in rec.negative
        side = inputs if is_input else outputs
        side.setdefault(str(row.carrier), set()).add(str(row.bus_carrier))
    links: list[Link] = []
    transmission: list[str] = []
    half: list[str] = []
    for carrier in sorted(set(inputs) | set(outputs)):
        ins, outs = inputs.get(carrier, set()), outputs.get(carrier, set())
        if len(ins | outs) < _MIN_BUS_CARRIERS or not ins or not outs:
            (half if carrier in unlabelled else transmission).append(carrier)
            continue
        links.append(Link(carrier, sorted(ins), sorted(outs)))
    half += sorted(unlabelled - set(inputs) - set(outputs))
    notes: list[str] = []
    if transmission:
        notes.append(
            "transmission links between one bus carrier left out: "
            + ", ".join(carrier_ref(c) for c in transmission)
        )
    if half:
        notes.append(
            "links with a port on a bus without a carrier left out: "
            + ", ".join(carrier_ref(c) for c in half)
        )
    return links, notes


def topology(record: Path) -> tuple[Topology, list[str]]:
    """The carrier-level topology of `record`, and its notes."""
    rec = _read(record)
    buses = rec.buses
    if buses is None or buses.empty or "carrier" not in buses.columns:
        msg = "the network has no buses to chart"
        raise UnprocessableError(msg)
    pairs = [
        (str(name), str(carrier))
        for name, carrier in zip(buses["name"], buses["carrier"], strict=True)
        if not pd.isna(carrier) and _is_name(carrier)
    ]
    carrier_of_bus = dict(pairs)
    hubs = sorted(set(carrier_of_bus.values()))
    if not hubs:
        msg = "the network's buses carry no carrier"
        raise UnprocessableError(msg)
    generators = _attached(rec, "Generator", carrier_of_bus)
    storage = _attached(rec, "Store", carrier_of_bus)
    notes: list[str] = []
    for carrier, bus in _attached(rec, "StorageUnit", carrier_of_bus).items():
        if carrier in storage:
            notes.append(
                f"{carrier_ref(carrier)} is both a store and a storage unit; drawn once"
            )
            continue
        storage[carrier] = bus
    links, link_notes = _links(rec, carrier_of_bus)
    return (
        Topology(
            buses=hubs,
            generators=sorted(generators.items()),
            storage=sorted(storage.items()),
            links=links,
        ),
        [*notes, *link_notes],
    )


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

    A workflow's store often carries its bus's name; the bus keeps the plain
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


def _positions(keys: list[Key], edges: list[Edge]) -> dict[Key, tuple[float, float]]:
    """Kamada-Kawai per connected component, components side by side.

    Raw layout units (a component spans about two), rounded to four decimals;
    the client fits them to its canvas.
    """
    graph = weighted_graph(keys, edges)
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
        placed = nx.kamada_kawai_layout(
            stable_subgraph(graph, component), weight="length"
        )
        xs = [float(p[0]) for p in placed.values()]
        left = min(xs)
        for key, point in placed.items():
            positions[key] = (float(point[0]) - left + offset, float(point[1]))
        offset += (max(xs) - left) + _COMPONENT_GAP
    return {key: (round(x, 4), round(y, 4)) for key, (x, y) in positions.items()}


def _capped(keys: list[Key], edges: list[Edge]) -> tuple[list[Key], list[Edge]]:
    """The first `MAX_NODES` nodes (hubs first) and the edges between them."""
    if len(keys) <= MAX_NODES:
        return keys, edges
    kept = keys[:MAX_NODES]
    present = set(kept)
    return kept, [e for e in edges if e[0] in present and e[1] in present]


def _sectors_of(keys: list[Key], topology: Topology) -> dict[Key, str]:
    """The sector of every node: a hub by its bus carrier, the rest by their own
    carrier, then the bus carrier they attach to or first feed."""
    bus_of = {("generator", c): b for c, b in topology.generators}
    bus_of |= {("storage", c): b for c, b in topology.storage}
    bus_of |= {("link", link.carrier): link.outputs[0] for link in topology.links}
    return {
        key: (sector_of(key[1]) or OTHER)
        if key[0] == "bus"
        else member_sector(key[1], bus_of.get(key))
        for key in keys
    }


def graph_data(topology: Topology) -> tuple[GraphData, list[str]]:
    """The laid-out graph of `topology`, and the notes for what it left out.

    A graph past `MAX_NODES` keeps every hub it can, then links, generators and
    storage in that order, and says how many nodes it dropped. A hub is
    coloured on the bus-carrier dimension, every other node on the carrier
    dimension, and every edge by the bus carrier it touches.
    """
    keys = _nodes(topology)
    edges = _edges(topology)
    if not edges:
        msg = "nothing to draw: no generator, storage or link names a bus carrier"
        raise UnprocessableError(msg)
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
    sector_of_key = _sectors_of(keys, topology)
    sectors: list[GraphSector] = []
    if len(set(sector_of_key.values())) >= _MIN_SECTORS:
        positions, sectors = layout(keys, edges, sector_of_key)
    else:
        positions = _positions(keys, edges)
    names = _names(keys)
    nodes = [
        GraphNode(
            name=names[key],
            kind=kind,
            dimension="bus_carrier" if kind == "bus" else "carrier",
            id=carrier,
            x=positions[key][0],
            y=positions[key][1],
        )
        for key in keys
        for kind, carrier in (key,)
    ]
    links = [
        GraphEdge(source=names[source], target=names[target], bus_carrier=bus)
        for source, target, bus, _ in edges
    ]
    return GraphData(nodes=nodes, edges=links, sectors=sectors), notes


class ConversionGraphSource:
    """Carrier topology of one network as a laid-out graph."""

    name: Final = "conversion_graph"
    binds: Final = "records"

    def render(
        self,
        definition: ConversionGraphChart,  # noqa: ARG002
        bound: Bound,
    ) -> ChartPayload:
        """Read the topology and lay out the graph."""
        records = list(bound.locals.values())
        found, notes = topology(records[0])
        data, cap_notes = graph_data(found)
        names = {
            *found.buses,
            *(c for c, _ in found.generators),
            *(c for c, _ in found.storage),
            *(link.carrier for link in found.links),
        }
        return ChartPayload(
            notes=[*notes, *cap_notes],
            carriers=carrier_styles(records, names),
            data=data,
        )

    def title(self, definition: ConversionGraphChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(
        self,
        definition: ConversionGraphChart,  # noqa: ARG002
        payload: ChartPayload,
    ) -> ChartLint:
        """What the payload draws, counted as its kind."""
        return graph_lint(payload)

    def check(self, definition: ConversionGraphChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = ConversionGraphSource()
