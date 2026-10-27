"""The `cost_treemap` source: system cost by sector, then carrier.

`system_cost` grouped by `[bus_carrier, carrier]` as the engine reports it,
each carrier placed in its sector (`RecordProfile.carrier_sector`: classified,
by name, else its bus carrier's), then summed per (sector, carrier): sectors
outside in `SECTORS` order, carriers inside. An empty or missing name is
`unassigned` (as in the sankey). Negative values (revenues) get a panel of
their own, and a note carries the net total.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pypsa_app.backend.schemas.charts import ChartSpec, CostTreemapQuery
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.treemap import treemap
from pypsa_app.backend.services.charts.currency import priced
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.sectors import SECTOR_OPTIONS
from pypsa_app.backend.services.charts.spec import chart_data

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel


class CostTreemapSource:
    """System cost of one network as a treemap."""

    name: Final = "cost_treemap"
    description = (
        "System cost of one network as a treemap: sectors outside, carriers "
        "inside, sized by cost. Revenues get a panel of their own."
    )
    query_model = CostTreemapQuery

    def render(
        self,
        form: str,
        query: BaseModel,  # noqa: ARG002
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Compute the cost by (sector, carrier) and compile it."""
        raw, unit = pair_frame(
            "system_cost", ("bus_carrier", "carrier"), records, network_ids
        )
        unit = priced(unit, records)
        profile = record_profile(records[0])
        raw["sector"] = [
            profile.carrier_sector(str(c), str(b))
            for b, c in zip(raw["bus_carrier"], raw["carrier"], strict=True)
        ]
        frame = (
            raw.groupby(["sector", "carrier"], sort=False)["value"].sum().reset_index()
        )
        drawn = treemap(frame, "sector", "carrier", unit, order=SECTOR_OPTIONS)
        notes: list[str] = []
        if any(s.get("name") == "Revenues" for s in drawn.option["series"]):
            notes.append(
                f"net system cost {format_quantity(float(frame['value'].sum()), unit)}"
                ": costs minus the revenues panel"
            )
        notes.extend(drawn.notes)
        names = {str(v) for v in frame["carrier"]}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
            data=chart_data(frame[["sector", "carrier", "value"]]),
        )


SOURCE = CostTreemapSource()
