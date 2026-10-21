"""The `conversion_graph` source: what converts into what, by carrier.

Pure topology from the record's connection views, no engine call. A link carrier
touching a single bus carrier is transmission and left out (noted). Every node
gets a sector: the record's classification (the profile's `carrier_sectors`,
written by the decision model) where there is one, else the name rules, else
the sector of the bus it sits on; the compiler encircles each sector.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

import pandas as pd

from pypsa_app.backend.schemas.charts import ChartData, ChartSpec, ConversionGraphQuery
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.graph import (
    Key,
    Link,
    Topology,
    conversion_graph,
)
from pypsa_app.backend.services.charts.profile import RecordProfile, record_profile
from pypsa_app.backend.services.charts.sectors import OTHER, sector_of
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

_EFFICIENCIES = ("efficiency", "efficiency2", "efficiency3", "efficiency4")
_MIN_BUS_CARRIERS = 2
_ATTACHED = ("Generator", "Store", "StorageUnit", "Load")
# Low-confidence classifications named in the note before "and n more".
_UNSURE_SHOWN = 8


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
    with record_sql(record) as sql:
        for component in ("Bus", *_ATTACHED, "Link"):
            if component not in sql.components:
                continue
            statics[component] = sql.query(
                f'SELECT * FROM "{sql.static(component)}"'  # noqa: S608 our own view name
            )
            if component in sql.connections:
                view = sql.connections_of(component)
                connections[component] = sql.query(
                    f'SELECT name, bus, role, order_key FROM "{view}"'  # noqa: S608 our own view name
                )
        if "Link" in sql.components:
            for attribute in _EFFICIENCIES:
                view = sql.attribute(attribute)
                frame = sql.query(
                    f"SELECT name, bus, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608 our own view name
                )
                low = frame[frame["value"] < 0]
                negative |= {
                    (str(n), str(b))
                    for n, b in zip(low["name"], low["bus"], strict=True)
                }
    return _Record(statics.pop("Bus", None), statics, connections, negative)


def _attached(
    rec: _Record, component: str, carrier_of_bus: dict[str, str], *, own: bool = False
) -> dict[str, str]:
    """Each carrier of a one-port component and the bus carrier most of it sits on.

    With `own`, a member without a carrier counts as its bus carrier's own
    (pypsa leaves a load's carrier empty by default), else it is left out.
    """
    conns = rec.connections.get(component)
    statics = rec.statics.get(component)
    if conns is None or statics is None:
        return {}
    if "carrier" not in statics.columns:
        if not own:
            return {}
        statics = statics.assign(carrier="")
    merged = conns[conns["role"] == "attached"].merge(
        statics[["name", "carrier"]], on="name", how="left"
    )
    merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
    if own:
        merged["carrier"] = merged["carrier"].where(
            merged["carrier"].map(_is_name), merged["bus_carrier"]
        )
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
            + ", ".join(transmission)
        )
    if half:
        notes.append(
            "links with a port on a bus without a carrier left out: " + ", ".join(half)
        )
    return links, notes


def topology(record: Path) -> tuple[Topology, list[str]]:
    """The carrier-level topology of `record`, and its notes."""
    rec = _read(record)
    buses = rec.buses
    if buses is None or buses.empty or "carrier" not in buses.columns:
        msg = "the network has no buses to chart"
        raise ChartRenderError(msg)
    pairs = [
        (str(name), str(carrier))
        for name, carrier in zip(buses["name"], buses["carrier"], strict=True)
        if not pd.isna(carrier) and _is_name(carrier)
    ]
    carrier_of_bus = dict(pairs)
    hubs = sorted(set(carrier_of_bus.values()))
    if not hubs:
        msg = "the network's buses carry no carrier"
        raise ChartRenderError(msg)
    generators = _attached(rec, "Generator", carrier_of_bus)
    storage = _attached(rec, "Store", carrier_of_bus)
    notes: list[str] = []
    for carrier, bus in _attached(rec, "StorageUnit", carrier_of_bus).items():
        if carrier in storage:
            notes.append(f"{carrier} is both a store and a storage unit; drawn once")
            continue
        storage[carrier] = bus
    links, link_notes = _links(rec, carrier_of_bus)
    loads = _attached(rec, "Load", carrier_of_bus, own=True)
    return (
        Topology(
            buses=hubs,
            generators=sorted(generators.items()),
            storage=sorted(storage.items()),
            links=links,
            loads=sorted(loads.items()),
        ),
        [*notes, *link_notes],
    )


def node_sectors(found: Topology, profile: RecordProfile) -> dict[Key, str]:
    """Every node's sector.

    A hub takes its bus carrier's sector from the profile (classified or by
    name). Another node takes its classified sector, else the name rules on
    its carrier, else the sector of the bus it sits on (a link: its first
    output bus), else `Other`.
    """
    of_bus = {b.name: b.sector or OTHER for b in profile.bus_carriers}
    sectors: dict[Key, str] = {}
    hubs = {
        *found.buses,
        *(b for _, b in found.generators),
        *(b for _, b in found.storage),
        *(b for _, b in found.loads),
        *(b for link in found.links for b in (*link.inputs, *link.outputs)),
    }
    for bus in hubs:
        sectors[("bus", bus)] = of_bus.get(bus) or sector_of(bus) or OTHER

    def pick(carrier: str, bus: str | None) -> str:
        classified = profile.carrier_sectors.get(carrier)
        if classified is not None:
            return classified
        by_name = sector_of(carrier)
        if by_name is not None:
            return by_name
        return sectors[("bus", bus)] if bus is not None else OTHER

    for carrier, bus in found.generators:
        sectors[("generator", carrier)] = pick(carrier, bus)
    for carrier, bus in found.storage:
        sectors[("storage", carrier)] = pick(carrier, bus)
    for carrier, bus in found.loads:
        sectors[("load", carrier)] = pick(carrier, bus)
    for link in found.links:
        first = link.outputs[0] if link.outputs else None
        sectors[("link", link.carrier)] = pick(link.carrier, first)
    return sectors


def _edges(found: Topology, sectors: dict[Key, str]) -> list[list[str | float | None]]:
    """Each edge the graph draws, as `(source, target, bus carrier, sector)`
    carriers, the sector the source node's."""
    rows: list[list[str | float | None]] = [
        [carrier, bus, bus, sectors[("generator", carrier)]]
        for carrier, bus in found.generators
    ]
    for carrier, bus in found.storage:
        rows.append([bus, carrier, bus, sectors[("bus", bus)]])
        rows.append([carrier, bus, bus, sectors[("storage", carrier)]])
    for link in found.links:
        rows += [
            [bus, link.carrier, bus, sectors[("bus", bus)]]
            for bus in dict.fromkeys(link.inputs)
        ]
        rows += [
            [link.carrier, bus, bus, sectors[("link", link.carrier)]]
            for bus in dict.fromkeys(link.outputs)
        ]
    return rows


def sector_notes(profile: RecordProfile) -> list[str]:
    notes: list[str] = []
    if not profile.classified:
        notes.append("sectors from name rules; no classification for this record yet")
    if profile.unsure:
        shown = ", ".join(profile.unsure[:_UNSURE_SHOWN])
        more = len(profile.unsure) - _UNSURE_SHOWN
        tail = f" and {more} more" if more > 0 else ""
        notes.append(f"classified with low confidence: {shown}{tail}")
    return notes


class ConversionGraphSource:
    """Carrier topology of one network as a graph."""

    name: Final = "conversion_graph"
    description = (
        "What converts into what in one network: bus carriers as hubs, with "
        "the generator, storage and conversion-link carriers between them, "
        "each sector in its own region. Structure only, no numbers."
    )
    query_model = ConversionGraphQuery

    def render(
        self,
        form: str,
        query: BaseModel,  # noqa: ARG002
        records: Sequence[Path],
        network_ids: Sequence[str],  # noqa: ARG002
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Read the topology, place every node in its sector and compile the graph."""
        profile = record_profile(records[0])
        found, notes = topology(records[0])
        sectors = node_sectors(found, profile)
        drawn, cap_notes = conversion_graph(found, sectors)
        names = {
            *found.buses,
            *(c for c, _ in found.generators),
            *(c for c, _ in found.storage),
            *(link.carrier for link in found.links),
        }
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            notes=[*notes, *cap_notes, *sector_notes(profile)],
            carriers=carrier_styles(records, names),
            data=ChartData(
                columns=["source", "target", "bus_carrier", "sector"],
                rows=_edges(found, sectors),
            ),
        )


SOURCE = ConversionGraphSource()
