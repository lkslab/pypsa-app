"""The existing capacity by fuel: the plant map's companion in numbers.

Reads the powerplantmatching list from the app's dataset store, keeps the
units the pinned workflow keeps (its `electricity.powerplants_filter`: in
service in the base year) and sums them by plant kind, as build_powerplants
selects them: of the countries wherever a unit stands (an offshore farm far
past the coast counts), or of a bbox. Every unit counts, the small ones and
the wind turbines and solar parks a map leaves out at continent scale.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    ChartData,
    ChartSpec,
    Encoding,
    PlantFleetQuery,
)
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.inputs import plants, windows
from pypsa_app.backend.services.charts.inputs.files import store_files

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

__all__ = ["SOURCE", "PlantFleetSource"]

_KIND: Final = "plant_kind"  # the plant map's colour dimension
_UNIT: Final = "GW"
# The least MW a note names (less reads as noise).
_NOTED_MW: Final = 50.0


class PlantFleetSource:
    """The existing capacity by fuel of the countries a study talks about."""

    name: Final = "plant_fleet"
    description = (
        "The existing power plants' capacity by fuel (GW) of a list of "
        "countries, a country or a bbox, from the app's dataset store, no run "
        "needed: the units the workflow keeps (in service in its base year), "
        "the small ones and the wind and solar parks included. Unset window "
        "counts the fork's default countries."
    )
    query_model = PlantFleetQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:  # noqa: ARG002
        return store_files("existing_plants", "onwind", None).all()

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:  # noqa: ARG002
        assert isinstance(query, PlantFleetQuery)  # noqa: S101
        files = store_files("existing_plants", "onwind", None)
        focus = windows.focus_for(query.window)
        window = windows.store_window(query.window, focus)
        found = plants.fleet(
            files.data, window, plants.plant_countries(focus.codes), files.query
        )
        kinds = [(kind, mw, units) for kind, mw, units in found.kinds if mw > 0]
        frame = pd.DataFrame(
            [(kind, mw / 1000) for kind, mw, _ in kinds], columns=[_KIND, "value"]
        )
        encoding = Encoding(x=_KIND)
        drawn = bars(frame, encoding, _UNIT, stacked=False)
        total = sum(mw for _, mw, _ in kinds)
        units = sum(n for _, _, n in kinds)
        where = (
            f"of {focus.label}, wherever they stand (offshore farms included)"
            if focus.codes
            else "inside the bbox"
        )
        notes = [f"{units:,} units, {total / 1000:,.1f} GW, {where}"]
        if found.left_out_mw >= _NOTED_MW:
            notes.append(
                "the workflow's powerplants_filter leaves out "
                f"{found.left_out_mw / 1000:,.1f} GW retired or not yet in service"
            )
        notes.append(f"{files.dataset} {files.version} from the app's dataset store")
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=_UNIT,
            notes=notes,
            carriers={kind: plants.KIND_STYLES[kind] for kind, _, _ in kinds},
            encoding=encoding,
            data=ChartData(
                columns=["kind", "capacity_mw", "units"],
                rows=[[kind, mw, units] for kind, mw, units in kinds],
            ),
        )


SOURCE = PlantFleetSource()
