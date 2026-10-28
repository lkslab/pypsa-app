"""The technology costs before any network: what technology-data says the
technologies of one family cost, read from the app's dataset store.

The input sibling of the `technology_costs` network chart, drawn the same way
(`sources.technology_costs.draw`) for a study whose run has not been solved:
with no network to say which rows it has, the family's `shown` rows are drawn,
its reference first, cut at `n`, then any `technologies` the query adds. The
family is the query's (input plot i16 leaves it to the decision model or the
agent), else `BASELINE_FAMILY`; the year is the query's, else the default table.
Colours are the client's: no network declares them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pypsa_app.backend.schemas.charts import ChartSpec, TechnologyCostsQuery
from pypsa_app.backend.services.charts.inputs.files import dataset_files
from pypsa_app.backend.services.charts.sources.technology_costs import (
    draw,
    named_family,
    read_costs,
    with_added,
    year_for,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.technology_table import (
    BASELINE_FAMILY,
    technology_table,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

__all__ = ["SOURCE", "TechnologyAssumptionsSource"]


class TechnologyAssumptionsSource:
    """One family of technologies compared on technology-data, no run needed."""

    name: Final = "technology_assumptions"
    description = (
        "What technology-data says the technologies of one family cost, from "
        "the app's dataset store, no network needed: investment and fixed O&M "
        "per kW out, running cost per MWh out, efficiency and CO2 on site, the "
        "family's reference first. family: building_heat, district_heat, "
        "hydrogen_supply, firm_power (default), wind_solar, synthetic_fuels, "
        "industry_steam, industry_firing; `technologies` adds rows of the same "
        "family; `year` picks the cost table."
    )
    query_model = TechnologyCostsQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:  # noqa: ARG002
        return dataset_files("costs").all()

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:  # noqa: ARG002
        assert isinstance(query, TechnologyCostsQuery)  # noqa: S101
        table = technology_table()
        family = named_family(query.family or BASELINE_FAMILY, table)
        year, year_note = year_for(query, None, missing="no planning horizon given")
        costs = read_costs(table, year)
        reference = query.reference or family.reference
        shown = [r for r in (reference, *family.shown) if r in costs]
        first = list(dict.fromkeys(shown))[: query.n]
        rows = with_added(first, query, family, costs, table)
        if len(rows) < 2:  # noqa: PLR2004
            msg = f"technology-data holds fewer than two rows of {family.id}"
            raise ChartRenderError(msg)
        return draw(
            self.name,
            form,
            family,
            rows,
            costs,
            table,
            year=year,
            year_note=year_note,
            styles={},
        )


SOURCE = TechnologyAssumptionsSource()
