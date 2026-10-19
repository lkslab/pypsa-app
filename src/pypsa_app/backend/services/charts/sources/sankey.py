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
        description="Flows under this share of the total flow are left out.",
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
    industry` link -> `gas for industry` bus) and draws as one chain.
    """
    edges: list[Edge] = []
    raw: dict[str, str] = {}
    own_ports = 0
    noise_count, noise_total = 0, 0.0
    floor = _NOISE * sum(abs(v) for *_, v in rows)
    buses = bus_carriers if bus_carriers is not None else {b for _, _, b, _ in rows}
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


class SankeySource:
    """Energy balance of one network as a sankey."""

    name: Final = "sankey"
    description = (
        "Energy flows of one network as a sankey: carriers supplying and "
        "drawing from each bus carrier, summed over the window. bus_carrier "
        "focuses one carrier, threshold drops the smallest flows."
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
        total = sum(e.value for e in edges)
        small = [e for e in edges if e.value < params.threshold * total]
        if small or noise_count:
            edges = [e for e in edges if e not in small]
            left_out = sum(e.value for e in small) + noise_total
            notes.append(
                f"{len(small) + noise_count} flows under "
                f"{f'{params.threshold:.1%}' if params.threshold else f'{_NOISE:g}'}"
                " of the total "
                f"flow left out ({left_out:g}"
                f"{' ' + unit if unit else ''})"
            )
        if not edges:
            msg = "threshold: every flow is under it; lower the threshold"
            raise ChartRenderError(msg)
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
