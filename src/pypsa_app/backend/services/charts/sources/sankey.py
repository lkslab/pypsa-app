"""The `sankey` source: a network's energy balance as flows between carriers.

A member named like a bus carrier gets a node of its own (`<X> supply`, `<X>
load`, `<X> net discharge`, `<X> net charge`, `<X> losses`) so no flow loops onto
its own node or merges with another bus; a member with no carrier at all counts
as its bus carrier's own. The record profile decides what is drawn at all: an
unsolved or multi-period record is refused, mass bus carriers are left out, and
the flows are laid out sector by sector.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.charts.aggregate import UNASSIGNED, pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.sankey import Edge, sankey
from pypsa_app.backend.services.charts.profile import RecordProfile, record_profile
from pypsa_app.backend.services.charts.sectors import sector_of, sector_rank
from pypsa_app.backend.services.charts.spec import (
    ChartData,
    ChartRenderError,
    ChartSpec,
)
from recordstats.query import COMPONENTS
from recordstats.vocabulary import (
    SnapshotWindow,  # noqa: TC001 pydantic resolves the annotation
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_STORAGE = ("Store", "StorageUnit")
_LINK = ("Link", "Process")
_PASSIVE = ("Line", "Transformer")
# One query each, so a generator and a load sharing a name keep their signs.
_REST = tuple(c for c in COMPONENTS if c not in {*_STORAGE, *_LINK, *_PASSIVE})
# Relative floor under which a value is float noise, not a flow.
_NOISE = 1e-9
_ENERGY_UNIT = "MWh"

Row = tuple[str, str, float]


class SankeyQuery(BaseModel):
    """Which part of the balance to draw."""

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None,
        description="Focus: keep only the flows into or out of this bus carrier.",
    )
    threshold: float = Field(
        default=0.01,
        ge=0,
        lt=1,
        description=(
            "Flows under this share of their bus carrier's flow are pooled into "
            "one 'other' node per side, so every bus carrier stays balanced."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the balance to a snapshot range."
    )


def _refuse_undrawable(profile: RecordProfile) -> None:
    """Refuse a record whose balance is not one optimised period."""
    if not profile.solved:
        msg = "the network is not solved; the sankey draws the optimised energy balance"
        raise ChartRenderError(msg)
    if profile.multi_period:
        periods = ", ".join(str(p) for p in profile.periods)
        msg = (
            f"the network has several periods ({periods}); the sankey draws one "
            "period and cannot pick one yet"
        )
        raise ChartRenderError(msg)


def _sector_order(row: tuple[str, str, str, float]) -> tuple[int, str, str]:
    """Sort key grouping rows by the bus carrier's sector, then bus carrier, then
    carrier: the compiler lays nodes out in first-appearance order, so this
    alone groups the drawing by sector.
    """
    _kind, carrier, bus_carrier, _value = row
    return sector_rank(sector_of(bus_carrier)), bus_carrier, carrier


def _own_flows(rows: list[tuple[str, str, str, float]]) -> int:
    """Rewrites, in place, the rows of carrier-less members as the bus carrier's
    own (`_edges` then draws them as `<X> supply` or `<X> load`), and returns
    how many. pypsa leaves a Load's carrier empty by default, so on many
    records the whole electricity demand would otherwise be one node named
    "unassigned". A link with no carrier is left alone: it is a conversion
    whose name is missing, not the bus's own flow.
    """
    count = 0
    for i, (kind, carrier, bus_carrier, value) in enumerate(rows):
        if carrier == UNASSIGNED and kind != "link" and bus_carrier != UNASSIGNED:
            rows[i] = (kind, bus_carrier, bus_carrier, value)
            count += 1
    return count


def _edges(
    rows: list[tuple[str, str, str, float]],
    bus_carriers: set[str] | None = None,
) -> tuple[list[Edge], dict[str, str], int, tuple[int, float]]:
    """Edges from `(kind, carrier, bus_carrier, value)` rows, the raw carrier behind
    each renamed node, the count of bus-own link ports, and the count and total
    of the rows dropped under the noise floor.

    `bus_carriers` is every bus carrier of the chart (defaults to those in
    `rows`): a load or generator named like any of them gets its own node, so a
    load carrier `electricity` on the AC buses never merges with an
    `electricity` bus carrier elsewhere. A link named like another bus carrier
    does merge, on purpose: that is the pass-through (`gas` -> `gas for
    industry` link -> `gas for industry` bus) and draws as one chain. A link
    named like the bus it draws *from* and feeding another (pypsa-earth's
    `biomass` plant on the `biomass` bus) is a conversion, not the bus: it
    gets a `<X> conversion` node, so the bus keeps its balance and the plant
    shows its loss. A link whose ports all sit on its namesake bus carrier is
    the bus itself (DC links on DC buses) and is not drawn.
    """
    edges: list[Edge] = []
    raw: dict[str, str] = {}
    own_ports = 0
    noise_count, noise_total = 0, 0.0
    floor = _NOISE * sum(abs(v) for *_, v in rows)
    buses = bus_carriers if bus_carriers is not None else {b for _, _, b, _ in rows}
    link_buses: dict[str, set[str]] = {}
    for kind, carrier, bus_carrier, _value in rows:
        if kind == "link":
            link_buses.setdefault(carrier, set()).add(bus_carrier)
    converters = {
        carrier
        for kind, carrier, bus_carrier, value in rows
        if kind == "link"
        and carrier == bus_carrier
        and value < 0
        and len(link_buses[carrier]) > 1
    }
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
        elif kind == "link" and carrier in converters:
            node = f"{carrier} conversion"
        elif carrier == bus_carrier and kind == "link":
            own_ports += 1
            continue
        elif carrier == bus_carrier or (kind == "rest" and carrier in buses):
            node = f"{carrier} {'supply' if value > 0 else 'load'}"
        if node != carrier:
            raw[node] = carrier
        source, target = (node, bus_carrier) if value > 0 else (bus_carrier, node)
        edges.append(Edge(source, target, abs(value), carrier))
    return edges, raw, own_ports, (noise_count, noise_total)


def _pool_small(
    edges: list[Edge], bus_carriers: set[str], threshold: float, raw: dict[str, str]
) -> tuple[list[Edge], int, float]:
    """`edges` with every flow under `threshold` of its bus carrier's throughput
    pooled into one `<X> other supply` or `<X> other use` edge per side, and how
    many flows and how much that pooled.

    The share is measured against the bus carrier the flow touches (the larger
    of its two sides), not the whole network: on a sector-coupled network one
    per cent of everything is more than most of a bus carrier's suppliers, and
    dropping them one by one left the bus visibly unbalanced. A pooled edge
    stands in for the dropped ones, so the node's two sides still agree. A flow
    between two bus carriers (a link named like the bus it feeds) is kept: it
    belongs to both balances. `raw` learns the bus behind each pooled node.
    """
    if threshold <= 0:
        return edges, 0, 0.0
    flow_in: dict[str, float] = {}
    flow_out: dict[str, float] = {}
    for e in edges:
        flow_out[e.source] = flow_out.get(e.source, 0.0) + e.value
        flow_in[e.target] = flow_in.get(e.target, 0.0) + e.value
    throughput = {
        b: max(flow_in.get(b, 0.0), flow_out.get(b, 0.0)) for b in bus_carriers
    }

    def side(e: Edge) -> tuple[str, bool] | None:
        """The bus carrier a small edge pools on and whether it supplies it."""
        at_target, at_source = e.target in throughput, e.source in throughput
        if at_target == at_source:
            return None
        bus = e.target if at_target else e.source
        return (bus, at_target) if e.value < threshold * throughput[bus] else None

    pooled: dict[tuple[str, bool], float] = {}
    for e in edges:
        if (key := side(e)) is not None:
            pooled[key] = pooled.get(key, 0.0) + e.value
    kept: list[Edge] = []
    placed: set[tuple[str, bool]] = set()
    count = 0
    for e in edges:
        key = side(e)
        if key is None:
            kept.append(e)
            continue
        count += 1
        if key in placed:
            continue
        placed.add(key)
        bus, supplies = key
        node = f"{bus} other {'supply' if supplies else 'use'}"
        raw[node] = bus
        kept.append(
            Edge(node, bus, pooled[key], bus)
            if supplies
            else Edge(bus, node, pooled[key], bus)
        )
    return kept, count, sum(pooled.values())


class SankeySource:
    """Energy balance of one network as a sankey."""

    name: Final = "sankey"
    description = (
        "Energy flows of one network as a sankey: carriers supplying and "
        "drawing from each bus carrier, summed over the window. bus_carrier "
        "focuses one carrier, threshold pools the smallest flows as 'other'."
    )
    query_model = SankeyQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Compute the balance, build the edges and compile them."""
        params = cast("SankeyQuery", query)  # parse_definition validated it
        profile = record_profile(records[0])
        _refuse_undrawable(profile)
        mass = profile.mass_bus_carriers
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
            raise ChartRenderError(msg)
        # The engine names a unit only when every bus agrees on one; buses left
        # without a unit, or split between MWh_el and MWh_th, are still MWh in
        # pypsa's energy balance (MW over hourly weightings).
        unit = unit or _ENERGY_UNIT
        own_flows = _own_flows(rows)
        bus_carriers = {b for _, _, b, _ in rows}
        if params.bus_carrier is not None:
            # focus before the noise floor, so the floor, the notes and the
            # left-out total all describe the focused chart
            focus = params.bus_carrier
            rows = [r for r in rows if r[2] == focus]
            if not rows:
                msg = f"bus_carrier: no flow touches {focus!r}"
                raise ChartRenderError(msg)
        rows.sort(key=_sector_order)
        edges, raw, own_ports, (noise_count, noise_total) = _edges(rows, bus_carriers)
        notes: list[str] = []
        if mass:
            listed = ", ".join(f"{c} ({u})" for c, u in sorted(mass.items()))
            notes.append(f"mass carriers left out, not energy: {listed}")
        if own_flows:
            notes.append(
                f"{own_flows} flows of members without a carrier drawn as their "
                "bus carrier's own supply or load"
            )
        if own_ports:
            notes.append(
                f"{own_ports} link flows on a bus carrier named like the link "
                "are the bus itself, not drawn"
            )
        if params.bus_carrier is not None and not edges:
            msg = f"bus_carrier: no flow touches {params.bus_carrier!r}"
            raise ChartRenderError(msg)
        edges, pooled, pooled_total = _pool_small(
            edges, bus_carriers, params.threshold, raw
        )
        if pooled:
            notes.append(
                f"{pooled} flows under {params.threshold:.1%} of their bus "
                f"carrier's flow pooled as other ({pooled_total:g} {unit})"
            )
        if noise_count:
            notes.append(
                f"{noise_count} flows under {_NOISE:g} of the total flow left out "
                f"({noise_total:g} {unit})"
            )
        keys: dict[str, tuple[str, str]] = {}
        for e in edges:
            for node in (e.source, e.target):
                keys[node] = (
                    ("bus_carrier", node)
                    if node in bus_carriers
                    else ("carrier", raw.get(node, node))
                )
        drawn, loop_notes = sankey(edges, keys, unit)
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(records, {value for _, value in keys.values()}),
            data=ChartData(
                columns=["source", "target", "value"],
                rows=[[e.source, e.target, e.value] for e in edges],
            ),
        )


SOURCE = SankeySource()
