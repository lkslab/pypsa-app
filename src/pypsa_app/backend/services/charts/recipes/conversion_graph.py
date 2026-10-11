"""The `conversion_graph` recipe: what converts into what, by carrier.

Pure topology, no numbers, so no engine call: the record's `Bus`, `Generator`,
`Store`, `StorageUnit` and `Link` connection views say which carrier attaches
to which bus carrier. Every bus carrier is a hub. A link carrier between two
or more bus carriers, with inputs and outputs, is a conversion; one touching a
single bus carrier is transmission and left out (noted). A link port with a
negative efficiency is an input. An empty or `-` carrier is skipped.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.kernel.record_views import (
    connection_table,
    record_sql,
    static_table,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.graph import (
    Link,
    Topology,
    conversion_graph,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_EFFICIENCIES = ("efficiency", "efficiency2", "efficiency3", "efficiency4")
_MIN_BUS_CARRIERS = 2


class ConversionGraphParams(BaseModel):
    """The graph takes no parameters."""

    model_config = ConfigDict(extra="forbid")


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value not in {"", "-"}


def _attached(
    record: Path, component: str, carrier_of_bus: dict[str, str]
) -> dict[str, str]:
    """Each carrier of a one-port component and the bus carrier most of it sits on."""
    conns = connection_table(record, component)
    statics = static_table(record, component)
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


def _negative_ports(record: Path) -> set[tuple[str, str]]:
    """`(link, bus)` ports whose static efficiency is negative: inputs."""
    with record_sql(record) as sql:
        if "Link" not in sql.components:
            return set()
        found: set[tuple[str, str]] = set()
        for attribute in _EFFICIENCIES:
            view = sql.attribute(attribute)
            frame = sql.query(
                f"SELECT name, bus, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608 our own view name
            )
            negative = frame[frame["value"] < 0]
            found |= {
                (str(n), str(b))
                for n, b in zip(negative["name"], negative["bus"], strict=True)
            }
        return found


def _links(
    record: Path, carrier_of_bus: dict[str, str]
) -> tuple[list[Link], list[str]]:
    conns = connection_table(record, "Link")
    statics = static_table(record, "Link")
    if conns is None or statics is None or "carrier" not in statics.columns:
        return [], []
    negative = _negative_ports(record)
    merged = conns.merge(statics[["name", "carrier"]], on="name", how="left")
    merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
    merged = merged[
        merged["carrier"].map(_is_name) & merged["bus_carrier"].map(_is_name)
    ]
    inputs: dict[str, set[str]] = {}
    outputs: dict[str, set[str]] = {}
    for row in merged.itertuples(index=False):
        is_input = row.role == "input" or (str(row.name), str(row.bus)) in negative
        side = inputs if is_input else outputs
        side.setdefault(str(row.carrier), set()).add(str(row.bus_carrier))
    links: list[Link] = []
    skipped: list[str] = []
    for carrier in sorted(set(inputs) | set(outputs)):
        ins, outs = inputs.get(carrier, set()), outputs.get(carrier, set())
        if len(ins | outs) < _MIN_BUS_CARRIERS or not ins or not outs:
            skipped.append(carrier)
            continue
        links.append(Link(carrier, sorted(ins), sorted(outs)))
    notes = (
        ["transmission links between one bus carrier left out: " + ", ".join(skipped)]
        if skipped
        else []
    )
    return links, notes


def topology(record: Path) -> tuple[Topology, list[str]]:
    """The carrier-level topology of `record`, and its notes."""
    buses = static_table(record, "Bus")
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
    generators = _attached(record, "Generator", carrier_of_bus)
    storage = _attached(record, "Store", carrier_of_bus)
    notes: list[str] = []
    for carrier, bus in _attached(record, "StorageUnit", carrier_of_bus).items():
        if carrier in storage:
            notes.append(f"{carrier} is both a store and a storage unit; drawn once")
            continue
        storage[carrier] = bus
    links, link_notes = _links(record, carrier_of_bus)
    return (
        Topology(
            buses=hubs,
            generators=sorted(generators.items()),
            storage=sorted(storage.items()),
            links=links,
        ),
        [*notes, *link_notes],
    )


class ConversionGraphRecipe:
    """Carrier topology of one network as a graph."""

    name = "conversion_graph"
    description = (
        "What converts into what in one network: bus carriers as hubs, with "
        "the generator, storage and conversion-link carriers between them. "
        "Structure only, no numbers."
    )
    params_model = ConversionGraphParams
    max_networks = 1
    lint = False

    def render(
        self,
        params: BaseModel,  # noqa: ARG002
        records: Sequence[Path],
        network_ids: Sequence[str],  # noqa: ARG002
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
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            notes=[*notes, *cap_notes],
            carriers=carrier_styles(records, names),
        )


RECIPE = ConversionGraphRecipe()
