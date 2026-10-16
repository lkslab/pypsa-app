"""The `conversion_graph` source: what converts into what, by carrier.

Pure topology from the record's connection views, no engine call. A link carrier
touching a single bus carrier is transmission and left out (noted).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

import pandas as pd
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.graph import (
    Link,
    Topology,
    conversion_graph,
)
from pypsa_app.backend.services.charts.spec import (
    ChartData,
    ChartRenderError,
    ChartSpec,
)
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_EFFICIENCIES = ("efficiency", "efficiency2", "efficiency3", "efficiency4")
_MIN_BUS_CARRIERS = 2
_ATTACHED = ("Generator", "Store", "StorageUnit")


class ConversionGraphQuery(BaseModel):
    """The graph takes no query fields."""

    model_config = ConfigDict(extra="forbid")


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
    return (
        Topology(
            buses=hubs,
            generators=sorted(generators.items()),
            storage=sorted(storage.items()),
            links=links,
        ),
        [*notes, *link_notes],
    )


def _edges(found: Topology) -> list[list[str | float | None]]:
    """Each edge the graph draws, as `(source, target, bus carrier)` carriers."""
    rows: list[list[str | float | None]] = [
        [carrier, bus, bus] for carrier, bus in found.generators
    ]
    for carrier, bus in found.storage:
        rows += [[bus, carrier, bus], [carrier, bus, bus]]
    for link in found.links:
        rows += [[bus, link.carrier, bus] for bus in dict.fromkeys(link.inputs)]
        rows += [[link.carrier, bus, bus] for bus in dict.fromkeys(link.outputs)]
    return rows


class ConversionGraphSource:
    """Carrier topology of one network as a graph."""

    name: Final = "conversion_graph"
    description = (
        "What converts into what in one network: bus carriers as hubs, with "
        "the generator, storage and conversion-link carriers between them. "
        "Structure only, no numbers."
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
        """Read the topology and compile the graph."""
        found, notes = topology(records[0])
        drawn, cap_notes = conversion_graph(found)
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
            notes=[*notes, *cap_notes],
            carriers=carrier_styles(records, names),
            data=ChartData(
                columns=["source", "target", "bus_carrier"], rows=_edges(found)
            ),
        )


SOURCE = ConversionGraphSource()
