"""The `cost_treemap` recipe: system cost by bus carrier, then carrier.

`system_cost` grouped by `[bus_carrier, carrier]`, exactly as the engine
reports it: bus carriers outside, carriers inside.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.treemap import treemap
from pypsa_app.backend.services.charts.spec import ChartSpec

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


UNASSIGNED = "unassigned"


class CostTreemapParams(BaseModel):
    """The treemap takes no parameters."""

    model_config = ConfigDict(extra="forbid")


class CostTreemapRecipe:
    """System cost of one network as a treemap."""

    name = "cost_treemap"
    description = (
        "System cost of one network as a treemap: bus carriers outside, "
        "carriers inside, sized by cost. Revenues get a panel of their own."
    )
    params_model = CostTreemapParams
    max_networks = 1
    lint = False

    def render(
        self,
        params: BaseModel,  # noqa: ARG002
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Compute the cost by (bus_carrier, carrier) and compile it."""
        frame, unit = pair_frame(
            "system_cost", ("bus_carrier", "carrier"), records, network_ids
        )
        frame = frame.replace({"": UNASSIGNED})
        drawn = treemap(frame, "bus_carrier", "carrier", unit)
        names = {str(v) for col in ("bus_carrier", "carrier") for v in frame[col]}
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            carriers=carrier_styles(records, names),
        )


RECIPE = CostTreemapRecipe()
