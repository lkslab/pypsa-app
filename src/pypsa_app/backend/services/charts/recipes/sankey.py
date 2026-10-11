"""The `sankey` recipe: a network's energy balance as flows between carriers.

Built from `energy_balance` grouped by `[carrier, bus_carrier]` and summed over
time; the numbers are the engine's, unchanged. A carrier that supplies a bus
carrier is an edge `carrier -> bus_carrier`, one that withdraws from it
`bus_carrier -> carrier`, so a conversion reads `A -> carrier -> B`. A name
that is both a carrier and a bus carrier is one node.

A member named like its bus carrier would be a flow from a node to itself, so
it gets a node of its own: a generator or load is `<X> supply` or `<X> load`
(the fossil `gas` generator, the `rural heat` load), each component read on its
own so a generator and a load sharing a name never cancel. A store or storage
unit is `<X> net discharge` or `<X> net charge`: the time-summed balance is the
net change, not the gross flow. Lines and transformers are passive, so what
they report is loss, drawn as `<X> losses`. A link or process named like its
bus carrier is that bus's own port: the bus node stands for it and its flow
there is not drawn (noted). Bus carriers in tonnes (co2) are mass, not energy,
and are left out (noted). An empty or missing carrier or bus carrier is `unassigned`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from agent_contract.statistics import (
    SnapshotWindow,  # noqa: TC001 pydantic resolves the annotation
)
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.sankey import Edge, sankey
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec
from pypsa_app.backend.services.statistics.query import COMPONENTS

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

Row = tuple[str, str, float]


class SankeyParams(BaseModel):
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


def _mass_bus_carriers(record: Path) -> dict[str, str]:
    """The bus carriers whose buses are in tonnes, with their unit."""
    with record_sql(record) as sql:
        if "unit" not in sql.static_columns("Bus"):
            return {}
        rows = sql.query(f"SELECT DISTINCT carrier, unit FROM {sql.static('Bus')}")  # noqa: S608 our own view name
    return {
        str(carrier): str(unit).strip()
        for carrier, unit in rows.itertuples(index=False)
        if isinstance(unit, str) and _TONNE_UNIT.match(unit.strip())
    }


def _edges(
    rows: list[tuple[str, str, str, float]],
) -> tuple[list[Edge], dict[str, str], int]:
    """Edges from `(kind, carrier, bus_carrier, value)` rows.

    Returns the edges, the raw carrier behind each edge-end node named apart
    from it, and how many link rows were a bus's own port. `kind` is
    `storage`, `link`, `passive` or `rest`.
    """
    edges: list[Edge] = []
    raw: dict[str, str] = {}
    own_ports = 0
    floor = _NOISE * sum(abs(v) for *_, v in rows)
    for kind, carrier, bus_carrier, value in rows:
        if abs(value) <= floor:
            continue
        node = carrier
        if kind == "storage":
            node = f"{carrier} net {'discharge' if value > 0 else 'charge'}"
        elif kind == "passive" and value < 0:
            node = f"{carrier} losses"
        elif carrier == bus_carrier:
            if kind == "link":
                own_ports += 1
                continue
            node = f"{carrier} {'supply' if value > 0 else 'load'}"
        if node != carrier:
            raw[node] = carrier
        source, target = (node, bus_carrier) if value > 0 else (bus_carrier, node)
        edges.append(Edge(source, target, abs(value), carrier))
    return edges, raw, own_ports


class SankeyRecipe:
    """Energy balance of one network as a sankey."""

    name = "sankey"
    description = (
        "Energy flows of one network as a sankey: carriers supplying and "
        "drawing from each bus carrier, summed over the window. bus_carrier "
        "focuses one carrier, threshold drops the smallest flows."
    )
    params_model = SankeyParams
    max_networks = 1
    lint = False

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Compute the balance, build the edges and compile them."""
        params = cast("SankeyParams", params)  # render_recipe validated it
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
            raise ChartRenderError(msg)
        bus_carriers = {b for _, _, b, _ in rows}
        edges, raw, own_ports = _edges(rows)
        notes: list[str] = []
        if mass:
            listed = ", ".join(f"{c} ({u})" for c, u in sorted(mass.items()))
            notes.append(f"mass carriers left out, not energy: {listed}")
        if own_ports:
            notes.append(
                f"{own_ports} link flows on a bus carrier named like the link "
                "are the bus itself, not drawn"
            )
        if params.bus_carrier is not None:
            focus = params.bus_carrier
            edges = [e for e in edges if focus in (e.source, e.target)]
            if not edges:
                msg = f"bus_carrier: no flow touches {focus!r}"
                raise ChartRenderError(msg)
        total = sum(e.value for e in edges)
        small = [e for e in edges if e.value < params.threshold * total]
        if small:
            edges = [e for e in edges if e not in small]
            notes.append(
                f"{len(small)} flows under {params.threshold:.1%} of the total "
                f"flow left out ({sum(e.value for e in small):g}"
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
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(records, {value for _, value in keys.values()}),
        )


RECIPE = SankeyRecipe()
