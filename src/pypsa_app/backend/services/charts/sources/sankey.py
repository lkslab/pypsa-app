"""The `sankey` source: a network's energy balance as flows between carriers.

A member named like its bus carrier gets a node of its own (`<X> supply`, `<X>
load`, `<X> net discharge`, `<X> net charge`, `<X> losses`) so no flow loops onto
its own node.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartPayload,
    SankeyChart,
    SankeyData,
    SankeyLink,
    SankeyNode,
)
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.display_names import display_name
from pypsa_app.backend.services.charts.quantity import format_quantity
from recordstats import COMPONENTS, open_record

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

# A bus unit in tonnes (`t`, `t_co2`, `Mt`): mass, not energy.
_TONNE_UNIT = re.compile(r"[kMG]?t(?:$|[_\W])", re.IGNORECASE)
_STORAGE = ("Store", "StorageUnit")
_LINK = ("Link", "Process")
_PASSIVE = ("Line", "Transformer")
# One query each, so a generator and a load sharing a name keep their signs.
_REST = tuple(c for c in COMPONENTS if c not in {*_STORAGE, *_LINK, *_PASSIVE})
# Relative floor under which a value is float noise, not a flow.
_NOISE = 1e-9
BACK_TO = "back to "

Row = tuple[str, str, float]
NodeKey = tuple[str, str]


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


def break_cycles(
    edges: list[Edge],
    unit: str | None = None,
    bus_carriers: frozenset[str] = frozenset(),
) -> tuple[list[Edge], list[str]]:
    """`edges` with every loop broken at its weakest edge, and a note per loop.

    The weakest edge `a -> b` is redirected to a leaf `back to b`, so its flow
    stays drawn and every total stays exact. Ties go to the edge names, so a
    summation order never decides. Nodes in `bus_carriers` are named as bus
    carriers in the notes, the others as carriers.
    """
    kept = list(edges)

    def shown(node: str) -> str:
        return display_name(node, "bus_carrier" if node in bus_carriers else "carrier")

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
            f"loop broken at {shown(weakest.source)} -> "
            f"{shown(weakest.target)} "
            f"({format_quantity(weakest.value, unit)}), "
            f"drawn as {BACK_TO + shown(weakest.target)!r}"
        )
    return kept, notes


def sankey_data(
    edges: list[Edge], node_keys: dict[str, NodeKey], unit: str | None = None
) -> tuple[SankeyData, list[str]]:
    """The sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's `(dimension, id)`; a node named apart from
    its carrier (`gas supply`) keeps the raw id, and a `back to X` leaf takes
    the key of `X`. Nodes sit in the order they first appear in the edges,
    links run by descending value.
    """
    bus_carriers = frozenset(
        n for n, (dim, _) in node_keys.items() if dim == "bus_carrier"
    )
    kept, notes = break_cycles(edges, unit, bus_carriers)
    names: list[str] = []
    for edge in kept:
        for name in (edge.source, edge.target):
            if name not in names:
                names.append(name)
    nodes = []
    for name in names:
        dimension, raw = node_keys.get(name) or node_keys[name.removeprefix(BACK_TO)]
        nodes.append(SankeyNode(name=name, dimension=dimension, id=raw))
    links = [
        SankeyLink(source=e.source, target=e.target, value=e.value, carrier=e.carrier)
        for e in sorted(kept, key=lambda e: (-e.value, e.source, e.target))
    ]
    return SankeyData(nodes=nodes, links=links), notes


def _mass_bus_carriers(record: Path) -> dict[str, str]:
    """The bus carriers whose buses are in tonnes, with their unit."""
    with open_record(record) as reader:
        if "unit" not in reader.static_columns("Bus"):
            return {}
        rows = reader.static("Bus", ["carrier", "unit"]).drop_duplicates(
            ["carrier", "unit"]
        )
    return {
        str(carrier): str(unit).strip()
        for carrier, unit in zip(rows["carrier"], rows["unit"], strict=True)
        if isinstance(unit, str) and _TONNE_UNIT.match(unit.strip())
    }


def _edges(
    rows: list[tuple[str, str, str, float]],
) -> tuple[list[Edge], dict[str, str], int, tuple[int, float]]:
    """Edges from `(kind, carrier, bus_carrier, value)` rows, the raw carrier behind
    each renamed node, the count of bus-own link ports, and the count and total
    of the rows dropped under the noise floor.
    """
    edges: list[Edge] = []
    raw: dict[str, str] = {}
    own_ports = 0
    noise_count, noise_total = 0, 0.0
    floor = _NOISE * sum(abs(v) for *_, v in rows)
    for kind, carrier, bus_carrier, value in rows:
        if abs(value) <= floor:
            noise_count += 1
            noise_total += abs(value)
            continue
        node = carrier
        if kind == "storage":
            node = f"{carrier} net {'discharge' if value > 0 else 'charge'}"
        elif kind == "passive" and value < 0:
            node = f"{carrier} {'net ' if carrier != bus_carrier else ''}losses"
        elif carrier == bus_carrier:
            if kind == "link":
                own_ports += 1
                continue
            node = f"{carrier} {'supply' if value > 0 else 'load'}"
        if node != carrier:
            raw[node] = carrier
        source, target = (node, bus_carrier) if value > 0 else (bus_carrier, node)
        edges.append(Edge(source, target, abs(value), carrier))
    return edges, raw, own_ports, (noise_count, noise_total)


class SankeySource:
    """Energy balance of one network as a sankey."""

    name: Final = "sankey"

    def render(
        self,
        definition: SankeyChart,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartPayload:
        """Compute the balance, build the edges and return them as the sankey."""
        params = definition.query
        mass = _mass_bus_carriers(records[0])
        rows: list[tuple[str, str, str, float]] = []
        unit: str | None = None
        for kind, components in (
            ("storage", _STORAGE),
            ("link", _LINK),
            ("passive", _PASSIVE),
            *(("rest", (c,)) for c in _REST),
        ):
            frame, part_unit = pair_frame(
                "energy_balance",
                ("carrier", "bus_carrier"),
                records,
                network_ids,
                window=params.window,
                time_sum=True,
                components=components,
                allow_empty=True,
            )
            unit = unit or part_unit
            rows.extend(
                (kind, str(c), str(b), float(v))
                for c, b, v in zip(
                    frame["carrier"], frame["bus_carrier"], frame["value"], strict=True
                )
                if str(b) not in mass
            )
        if not rows:
            msg = "the network has no energy flow to draw"
            raise UnprocessableError(msg)
        bus_carriers = {b for _, _, b, _ in rows}
        if params.bus_carrier is not None:
            # focus before the noise floor, so the floor, the notes and the
            # left-out total all describe the focused chart
            focus = params.bus_carrier
            rows = [r for r in rows if r[2] == focus]
            if not rows:
                msg = f"bus_carrier: no flow touches {focus!r}"
                raise UnprocessableError(msg)
        edges, raw, own_ports, (noise_count, noise_total) = _edges(rows)
        notes: list[str] = []
        if mass:
            listed = ", ".join(
                f"{display_name(c, 'bus_carrier')} ({u})"
                for c, u in sorted(mass.items())
            )
            notes.append(f"mass carriers left out, not energy: {listed}")
        if own_ports:
            notes.append(
                f"{own_ports} link flows on a bus carrier named like the link "
                "are the bus itself, not drawn"
            )
        if params.bus_carrier is not None and not edges:
            msg = f"bus_carrier: no flow touches {params.bus_carrier!r}"
            raise UnprocessableError(msg)
        total = sum(e.value for e in edges)
        small = [e for e in edges if e.value < params.threshold * total]
        if small or noise_count:
            edges = [e for e in edges if e not in small]
            left_out = sum(e.value for e in small) + noise_total
            notes.append(
                f"{len(small) + noise_count} flows under "
                f"{f'{params.threshold:.1%}' if params.threshold else f'{_NOISE:g}'}"
                " of the total "
                f"flow left out ({format_quantity(left_out, unit)})"
            )
        if not edges:
            msg = "threshold: every flow is under it; lower the threshold"
            raise UnprocessableError(msg)
        keys: dict[str, NodeKey] = {}
        for e in edges:
            for node in (e.source, e.target):
                keys[node] = (
                    ("bus_carrier", node)
                    if node in bus_carriers
                    else ("carrier", raw.get(node, node))
                )
        data, loop_notes = sankey_data(edges, keys, unit)
        return ChartPayload(
            data=data,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(records, {value for _, value in keys.values()}),
        )


SOURCE = SankeySource()
