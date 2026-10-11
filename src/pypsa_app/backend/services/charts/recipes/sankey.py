"""The `sankey` recipe: a network's energy balance as flows between carriers.

Built from `energy_balance` grouped by `[carrier, bus_carrier]` and summed over
time; the numbers are the engine's, unchanged. A carrier that supplies a bus
carrier is an edge `carrier -> bus_carrier`, one that withdraws from it
`bus_carrier -> carrier`, so a conversion reads `A -> carrier -> B`. A name
that is both a carrier and a bus carrier is one node, and a flow from a name
to itself is no edge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from agent_contract.statistics import (
    SnapshotWindow,  # noqa: TC001 pydantic resolves the annotation
)
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.sankey import Edge, sankey
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

UNASSIGNED = "unassigned"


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


def _edges(frame_rows: list[tuple[str, str, float]]) -> list[Edge]:
    edges: list[Edge] = []
    for carrier, bus_carrier, value in frame_rows:
        if value == 0:
            continue
        source, target = (carrier, bus_carrier) if value > 0 else (bus_carrier, carrier)
        if source != target:
            edges.append(Edge(source, target, abs(value), carrier))
    return edges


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
        frame, unit = pair_frame(
            "energy_balance",
            ("carrier", "bus_carrier"),
            records,
            network_ids,
            window=params.window,
            time_sum=True,
        )
        rows = [
            (str(c) or UNASSIGNED, str(b), float(v))
            for c, b, v in zip(
                frame["carrier"], frame["bus_carrier"], frame["value"], strict=True
            )
        ]
        bus_carriers = {b for _, b, _ in rows}
        edges = _edges(rows)
        if params.bus_carrier is not None:
            focus = params.bus_carrier
            edges = [e for e in edges if focus in (e.source, e.target)]
            if not edges:
                msg = f"bus_carrier: no flow touches {focus!r}"
                raise ChartRenderError(msg)
        notes: list[str] = []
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
        dims: dict[str, str] = {}
        for e in edges:
            for node in (e.source, e.target):
                dims[node] = "bus_carrier" if node in bus_carriers else "carrier"
        drawn, loop_notes = sankey(edges, dims, unit)
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(records, dims),
        )


RECIPE = SankeyRecipe()
