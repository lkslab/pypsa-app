"""The `sankey` source: a network's energy balance as flows between carriers.

A member named like its bus carrier gets a node of its own (`<X> supply`, `<X>
load`, `<X> net discharge`, `<X> net charge`, `<X> losses`) so no flow loops onto
its own node.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    SankeyChart,
    SankeyData,
    SankeyLink,
    SankeyNode,
)
from pypsa_app.backend.services.charts.aggregate import UNASSIGNED, pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import sankey_lint
from pypsa_app.backend.services.charts.notes import carrier_ref
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import COMPONENTS, is_mass_unit, open_record

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.charts.bind import Bound

_STORAGE = ("Store", "StorageUnit")
_LINK = ("Link", "Process")
_PASSIVE = ("Line", "Transformer")
# One query each, so a generator and a load sharing a name keep their signs.
_REST = tuple(c for c in COMPONENTS if c not in {*_STORAGE, *_LINK, *_PASSIVE})
# Relative floor under which a value is float noise, not a flow.
_NOISE = 1e-9
# Unspecified units keep the conventional PyPSA energy basis. Electrical, thermal
# and fuel (heating value) MWh are on the same scale; explicit prefixes must be
# converted.
_MWH_SCALE = {"": 1e-6, "k": 1e-3, "M": 1.0, "G": 1e3, "T": 1e6, "P": 1e9}
_ENERGY = re.compile(r"([kMGTP]?)Wh(?:_(?:el|th|LHV|HHV))?")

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


def _tied(value: float) -> float:
    """`value` to nine significant digits, so solver noise never orders edges."""
    return float(f"{value:.9g}")


def break_cycles(
    edges: list[Edge],
    unit: str | None = None,
    bus_carriers: frozenset[str] = frozenset(),
) -> tuple[list[Edge], list[Edge], list[str]]:
    """`edges` split into the kept DAG, the cut edges, and a note per loop.

    Each loop is cut at its weakest edge; the cut keeps its real target so the
    client draws it as a return pipe. Cuts sharing `(source, target, carrier)`
    merge by adding their values. Values equal to nine significant digits tie
    and ties go to the edge names, so float noise below that does not decide;
    the links and returns sort the same way. Nodes in `bus_carriers` are named
    as bus carriers in the notes, the others as carriers (tokens the client labels).
    """
    kept = list(edges)

    def shown(node: str) -> str:
        return carrier_ref(node, "bus_carrier" if node in bus_carriers else "carrier")

    returns: list[Edge] = []
    notes: list[str] = []
    while (cycle := find_cycle(kept)) is not None:
        weakest = min(cycle, key=lambda e: (_tied(e.value), e.source, e.target))
        kept.remove(weakest)
        key = (weakest.source, weakest.target, weakest.carrier)
        twin = next(
            (
                i
                for i, e in enumerate(returns)
                if (e.source, e.target, e.carrier) == key
            ),
            None,
        )
        if twin is None:
            returns.append(weakest)
        else:
            returns[twin] = Edge(*key[:2], returns[twin].value + weakest.value, key[2])
        notes.append(
            f"loop broken at {shown(weakest.source)} -> "
            f"{shown(weakest.target)} "
            f"({format_quantity(weakest.value, unit)}), "
            "drawn as a return pipe below the diagram"
        )
    return kept, returns, notes


def sankey_data(
    edges: list[Edge], node_keys: dict[str, NodeKey], unit: str | None = None
) -> tuple[SankeyData, list[str]]:
    """The sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's `(dimension, id)`; a node named apart from
    its carrier (`gas supply`) keeps the raw id. Nodes sit in the order they
    first appear in the kept edges, then the returns; links and returns run by
    descending value.
    """
    bus_carriers = frozenset(
        n for n, (dim, _) in node_keys.items() if dim == "bus_carrier"
    )
    kept, returns, notes = break_cycles(edges, unit, bus_carriers)
    names: list[str] = []
    for edge in [*kept, *returns]:
        for name in (edge.source, edge.target):
            if name not in names:
                names.append(name)
    nodes = [
        SankeyNode(name=name, dimension=node_keys[name][0], id=node_keys[name][1])
        for name in names
    ]

    def wire(group: list[Edge]) -> list[SankeyLink]:
        return [
            SankeyLink(
                source=e.source, target=e.target, value=e.value, carrier=e.carrier
            )
            for e in sorted(group, key=lambda e: (-_tied(e.value), e.source, e.target))
        ]

    return SankeyData(nodes=nodes, links=wire(kept), returns=wire(returns)), notes


def _bus_metadata(record: Path) -> dict[str, tuple[str, str]]:
    """Bus name to carrier and unit, preserving the unit of each individual bus."""
    with open_record(record) as reader:
        if "Bus" not in reader.components:
            return {}
        columns = [c for c in ("carrier", "unit") if c in reader.static_columns("Bus")]
        buses = reader.static("Bus", columns).reindex(
            columns=["name", "carrier", "unit"]
        )
    return {
        str(bus): (
            carrier if isinstance(carrier, str) and carrier else UNASSIGNED,
            unit.strip() if isinstance(unit, str) else "",
        )
        for bus, carrier, unit in buses.itertuples(index=False, name=None)
    }


def _energy_basis(unit: str) -> tuple[float, str]:
    """A multiplier and the resulting unit; unknown units keep their own basis.

    A unit with a space in it is a label, not a unit (PyPSA-Eur writes `land
    transport` on its land transport oil buses), and reads as unspecified.
    """
    if not unit or any(c.isspace() for c in unit):
        return 1.0, "MWh"
    match = _ENERGY.fullmatch(unit)
    return (_MWH_SCALE[match[1]], "MWh") if match else (1.0, unit)


def _balance_rows(
    definition: SankeyChart, bound: Bound
) -> tuple[list[tuple[str, str, str, float]], str | None, dict[str, str], set[str]]:
    records = list(bound.locals.values())
    buses = _bus_metadata(records[0])
    mass = {carrier: unit for carrier, unit in buses.values() if is_mass_unit(unit)}
    focus = definition.query.bus_carrier
    units: set[str] = set()
    bus_carriers: set[str] = set()
    rows: list[tuple[str, str, str, float]] = []
    for kind, components in (
        ("storage", _STORAGE),
        ("link", _LINK),
        ("passive", _PASSIVE),
        *(("rest", (c,)) for c in _REST),
    ):
        frame, _ = pair_frame(
            "energy_balance",
            ("carrier", "bus"),
            records,
            list(bound.locals),
            window=definition.query.window,
            time_sum=True,
            components=components,
            allow_empty=True,
            limit_rows=False,
        )
        totals: dict[tuple[str, str], float] = defaultdict(float)
        for carrier, bus, value in frame.itertuples(index=False, name=None):
            bus_carrier, bus_unit = buses[bus]
            if is_mass_unit(bus_unit):
                continue
            bus_carriers.add(bus_carrier)
            if focus is not None and bus_carrier != focus:
                continue
            factor, unit = _energy_basis(bus_unit)
            if value:
                units.add(unit)
            totals[carrier, bus_carrier] += float(value) * factor
        require_within_row_limit(len(rows) + len(totals))
        rows.extend((kind, *key, value) for key, value in totals.items())
    common_unit = next(iter(units)) if len(units) == 1 else None
    return rows, common_unit, mass, bus_carriers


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
    binds: Final = "records"

    def render(self, definition: SankeyChart, bound: Bound) -> ChartPayload:
        """Compute the balance, build the edges and return them as the sankey."""
        params = definition.query
        rows, unit, mass, bus_carriers = _balance_rows(definition, bound)
        if not rows:
            if params.bus_carrier is not None:
                msg = f"bus_carrier: no flow touches {params.bus_carrier!r}"
            else:
                msg = "the network has no energy flow to draw"
            raise UnprocessableError(msg)
        edges, raw, own_ports, (noise_count, noise_total) = _edges(rows)
        notes: list[str] = []
        if mass:
            listed = ", ".join(
                f"{carrier_ref(c, 'bus_carrier')} ({u})"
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
            carriers=carrier_styles(
                list(bound.locals.values()), {value for _, value in keys.values()}
            ),
        )

    def title(self, definition: SankeyChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: SankeyChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return sankey_lint(payload)

    def check(self, definition: SankeyChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = SankeySource()
