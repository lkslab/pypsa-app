"""The `sankey` source: a network's energy balance as flows between carriers.

A member named like a bus carrier gets a node of its own (`<X> supply`, `<X>
load`, `<X> net discharge`, `<X> net charge`, `<X> losses`) so no flow loops onto
its own node or merges with another bus; a member with no carrier at all counts
as its bus carrier's own. The record profile decides what is drawn at all: an
unsolved record is refused, mass bus carriers are left out, the flows are laid
out sector by sector, and a multi-period record draws one panel per period
(or the one `period` asked for).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.charts.aggregate import UNASSIGNED, pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.sankey import (
    Edge,
    Panel,
    sankey,
    sankey_panels,
)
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
# How many folded-away bus carriers a note names before counting the rest.
_LISTED = 6

Row = tuple[str, str, float]


class SankeyQuery(BaseModel):
    """Which part of the balance to draw."""

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None,
        description="Focus: keep only the flows into or out of this bus carrier.",
    )
    threshold: float = Field(
        default=0.02,
        ge=0,
        lt=1,
        description=(
            "Flows under this share of their bus carrier's flow are pooled into "
            "one 'other' node per side, so every bus carrier stays balanced; a "
            "bus carrier under this share of the largest one folds away entirely."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the balance to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description=(
            "Multi-period networks: draw this investment period alone; by "
            "default every period is drawn, one panel each."
        ),
    )


def _refuse_undrawable(profile: RecordProfile, period: int | None) -> None:
    """Refuse an unsolved record, and a `period` the record does not have."""
    if not profile.solved:
        msg = "the network is not solved; the sankey draws the optimised energy balance"
        raise ChartRenderError(msg)
    if period is None:
        return
    if not profile.multi_period:
        msg = "period: the network has one period; leave period unset"
        raise ChartRenderError(msg)
    if period not in profile.periods:
        periods = ", ".join(str(p) for p in profile.periods)
        msg = f"period: the network has no period {period}; it has {periods}"
        raise ChartRenderError(msg)


def _sort_rows(rows: list[tuple[str, str, str, float]]) -> None:
    """Sorts `rows` in place by the bus carrier's sector, then the bus
    carriers by throughput (largest first), then the flows by size (largest
    first), names breaking ties. The compiler lays nodes out in first-appearance
    order and ECharts relaxes from there, so this groups the drawing by sector
    and starts every column with its biggest flows at the top.
    """
    throughput: dict[str, float] = {}
    for _kind, _carrier, bus_carrier, value in rows:
        throughput[bus_carrier] = throughput.get(bus_carrier, 0.0) + abs(value)

    def key(row: tuple[str, str, str, float]) -> tuple[int, float, str, float, str]:
        _kind, carrier, bus_carrier, value = row
        return (
            sector_rank(sector_of(bus_carrier)),
            -throughput[bus_carrier],
            bus_carrier,
            -abs(value),
            carrier,
        )

    rows.sort(key=key)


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


@dataclass(frozen=True)
class Pooling:
    """What `_pool_small` did to the edges."""

    edges: list[Edge]
    #: flows folded into an `other` node that is drawn, and their total
    pooled: int
    pooled_total: float
    #: flows whose pool stayed under the threshold itself, or sat on a minor
    #: bus carrier, left out; and their total
    left_out: int
    left_out_total: float
    #: bus carriers under the threshold of the largest, folded away entirely
    minor: tuple[str, ...]


# `_pool_small`'s verdict on an edge that leaves the drawing without a pool.
_DROP = ("", False)


def _pool_small(
    edges: list[Edge], bus_carriers: set[str], threshold: float, raw: dict[str, str]
) -> Pooling:
    """`edges` with the small flows folded into one `<X> other supply` or
    `<X> other use` edge per bus carrier and side.

    Two levels. A bus carrier whose throughput is under `threshold` of the
    largest one is minor: its own flows leave the drawing, and what reaches it
    from a major bus carrier pools on that side, so a home battery or a water
    tank does not draw a chain of its own. On a major bus carrier a flow under
    `threshold` of its throughput pools on the side it is on; a pool that
    stays under the threshold itself is left out rather than drawn as a
    sliver. The share is the bus carrier's own, not the network's: on a
    sector-coupled network one per cent of everything is more than most of a
    bus carrier's suppliers. A flow between two major bus carriers (a link
    named like the bus it feeds) is kept: it belongs to both balances. `raw`
    learns the bus behind each pooled node.
    """
    if threshold <= 0:
        return Pooling(edges, 0, 0.0, 0, 0.0, ())
    flow_in: dict[str, float] = {}
    flow_out: dict[str, float] = {}
    for e in edges:
        flow_out[e.source] = flow_out.get(e.source, 0.0) + e.value
        flow_in[e.target] = flow_in.get(e.target, 0.0) + e.value
    throughput = {
        b: max(flow_in.get(b, 0.0), flow_out.get(b, 0.0)) for b in bus_carriers
    }
    largest = max(throughput.values(), default=0.0)
    minor = {b for b, t in throughput.items() if t < threshold * largest}

    def verdict(e: Edge) -> tuple[str, bool] | None:
        """None to keep; `(bus, supplies)` to pool on that side; `_DROP`."""
        ends = [b for b in (e.source, e.target) if b in throughput]
        majors = [b for b in ends if b not in minor]
        if not ends:
            return None
        if not majors:
            return _DROP
        if len(majors) > 1:
            return None
        bus = majors[0]
        if len(ends) == 1 and e.value >= threshold * throughput[bus]:
            return None
        return (bus, e.target == bus)

    pools: dict[tuple[str, bool], float] = {}
    for e in edges:
        key = verdict(e)
        if key is not None and key != _DROP:
            pools[key] = pools.get(key, 0.0) + e.value
    shown = {k for k, v in pools.items() if v >= threshold * throughput[k[0]]}
    kept: list[Edge] = []
    placed: set[tuple[str, bool]] = set()
    pooled, pooled_total, left_out, left_out_total = 0, 0.0, 0, 0.0
    for e in edges:
        key = verdict(e)
        if key is None:
            kept.append(e)
            continue
        if key == _DROP or key not in shown:
            left_out += 1
            left_out_total += e.value
            continue
        pooled += 1
        pooled_total += e.value
        if key in placed:
            continue
        placed.add(key)
        bus, supplies = key
        node = f"{bus} other {'supply' if supplies else 'use'}"
        raw[node] = bus
        kept.append(
            Edge(node, bus, pools[key], bus)
            if supplies
            else Edge(bus, node, pools[key], bus)
        )
    return Pooling(
        kept, pooled, pooled_total, left_out, left_out_total, tuple(sorted(minor))
    )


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
        _refuse_undrawable(profile, params.period)
        mass = profile.mass_bus_carriers
        # One bucket of rows per period drawn: the periods asked for, in the
        # profile's order, or the one bucket of a single-period record.
        periods = (
            [str(p) for p in profile.periods if params.period in (None, p)]
            if profile.multi_period
            else [None]
        )
        buckets: dict[str | None, list[tuple[str, str, str, float]]] = {
            p: [] for p in periods
        }
        keys = (
            ("period", "carrier", "bus_carrier")
            if profile.multi_period
            else ("carrier", "bus_carrier")
        )
        unit: str | None = None
        for kind, components in (
            ("storage", _STORAGE),
            ("link", _LINK),
            ("passive", _PASSIVE),
            *(("rest", (c,)) for c in _REST),
        ):
            frame, part_unit = pair_frame(
                "energy_balance",
                keys,
                records,
                network_ids,
                window=params.window,
                time_sum=True,
                components=components,
                allow_empty=True,
            )
            unit = unit or part_unit
            period_of = frame["period"] if "period" in frame else [None] * len(frame)
            for p, c, b, v in zip(
                period_of,
                frame["carrier"],
                frame["bus_carrier"],
                frame["value"],
                strict=True,
            ):
                bucket = buckets.get(None if p is None else str(p))
                if bucket is not None and str(b) not in mass:
                    bucket.append((kind, str(c), str(b), float(v)))
        if not any(buckets.values()):
            msg = "the network has no energy flow to draw"
            raise ChartRenderError(msg)
        # The engine names a unit only when every bus agrees on one; buses left
        # without a unit, or split between MWh_el and MWh_th, are still MWh in
        # pypsa's energy balance (MW over hourly weightings).
        unit = unit or _ENERGY_UNIT
        notes: list[str] = []
        if mass:
            listed = ", ".join(f"{c} ({u})" for c, u in sorted(mass.items()))
            notes.append(f"mass carriers left out, not energy: {listed}")
        panels: list[Panel] = []
        for period, rows in buckets.items():
            if not rows:
                notes.append(f"{period}: no energy flow in this period")
                continue
            edges, node_keys, panel_notes = _panel_edges(rows, params, unit)
            prefix = f"{period}: " if period is not None else ""
            notes.extend(prefix + n for n in panel_notes)
            panels.append((period or "", edges, node_keys))
        if params.period is not None:
            all_periods = ", ".join(str(p) for p in profile.periods)
            notes.append(f"period {params.period} drawn alone of {all_periods}")
        if len(panels) == 1:
            [(_title, edges, node_keys)] = panels
            drawn, loop_notes = sankey(edges, node_keys, unit)
            columns = ["source", "target", "value"]
            data_rows: list[list[object]] = [
                [e.source, e.target, e.value] for e in edges
            ]
        else:
            drawn, loop_notes = sankey_panels(panels, unit)
            columns = ["period", "source", "target", "value"]
            data_rows = [
                [title, e.source, e.target, e.value]
                for title, edges, _keys in panels
                for e in edges
            ]
        carriers = {
            value for _t, _e, node_keys in panels for _d, value in node_keys.values()
        }
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(records, carriers),
            data=ChartData(columns=columns, rows=data_rows),
        )


def _panel_edges(
    rows: list[tuple[str, str, str, float]], params: SankeyQuery, unit: str
) -> tuple[list[Edge], dict[str, tuple[str, str]], list[str]]:
    """The edges of one period's `rows`, each node's colorKey, and the notes:
    own flows renamed, own ports dropped, the focus applied, the smallest
    flows pooled.
    """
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
    _sort_rows(rows)
    edges, raw, own_ports, (noise_count, noise_total) = _edges(rows, bus_carriers)
    notes: list[str] = []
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
    pooling = _pool_small(edges, bus_carriers, params.threshold, raw)
    edges = pooling.edges
    share = f"{params.threshold:.1%}"
    if pooling.minor:
        names = ", ".join(pooling.minor[:_LISTED]) + (
            f" and {len(pooling.minor) - _LISTED} more"
            if len(pooling.minor) > _LISTED
            else ""
        )
        notes.append(
            f"{len(pooling.minor)} bus carriers under {share} of the largest "
            f"folded into their neighbours' other: {names}"
        )
    if pooling.pooled:
        notes.append(
            f"{pooling.pooled} flows under {share} of their bus carrier's flow "
            f"pooled as other ({pooling.pooled_total:g} {unit})"
        )
    if pooling.left_out:
        notes.append(
            f"{pooling.left_out} flows under {share} of their bus carrier's flow "
            f"left out, too small to pool ({pooling.left_out_total:g} {unit})"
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
    return edges, keys, notes


SOURCE = SankeySource()
