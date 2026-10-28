"""Today's industrial heat demand by temperature band, from the app's dataset
store.

Reads `industry_heat_demand.csv`, precomputed by
`scripts/precompute_input_tables.py` from the fork's own industry chain: the
endogenous sector ratios (JRC-IDEES energy per tonne of product, the process
heat split into temperature bands by the Fleiter et al. 2025 shares) times
today's production per country, in TWh a year per country, sector and band.
One bar per band in temperature order, stacked by sector (or by country),
summed over the window's countries. The three upper bands are the demand the
model's endogenous industry heat prices per band (heat pumps, electric and
biomass boilers, gas, hydrogen); the lowest is its low-temperature heat load.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartData,
    ChartSpec,
    Encoding,
    IndustryHeatQuery,
)
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.inputs import windows
from pypsa_app.backend.services.charts.inputs.files import store_files
from pypsa_app.backend.services.charts.inputs.industry import SECTOR_STYLES
from pypsa_app.backend.services.charts.inputs.shapes import COUNTRY_NAMES
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

__all__ = ["BANDS", "SOURCE", "IndustryHeatSource", "demand"]

_LAYER: Final = "industry_heat"
_UNIT: Final = "TWh/a"
# The series dimension of the sector stack: not `sector`, which the client
# colours from the model's sector palette (Power, Heat, ...), so the
# industrial sectors keep the colours of the industrial sites map.
_SECTOR: Final = "industry_sector"
# The table's bands in temperature order and how the chart names them.
BANDS: Final[dict[str, str]] = {
    "heat<100": "below 100 °C",
    "heat100-200": "100 to 200 °C",
    "heat200-500": "200 to 500 °C",
    "heat500+": "above 500 °C",
}
_PRICED = ("heat100-200", "heat200-500", "heat500+")
_COLUMNS: Final = ("country", "sector", "band", "twh")


def _read(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_csv(path)
    except (OSError, ValueError) as exc:
        msg = f"{path.name} is not a table of industrial heat demand: {exc}"
        raise ChartRenderError(msg) from exc
    missing = set(_COLUMNS) - set(frame.columns)
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(sorted(missing))}"
        raise ChartRenderError(msg)
    return frame


def demand(path: Path, countries: tuple[str, ...]) -> tuple[pd.DataFrame, list[str]]:
    """The rows of `countries`, and the countries the table has no row for."""
    frame = _read(path)
    frame = frame[frame["country"].isin(countries) & (frame["twh"] > 0)]
    if frame.empty:
        msg = f"the industrial heat table has no figure for {', '.join(countries)}"
        raise ChartRenderError(msg)
    held = set(frame["country"])
    return frame, [c for c in countries if c not in held]


class IndustryHeatSource:
    """The industrial process heat of the countries a study talks about, per
    temperature band."""

    name: Final = "industry_heat"
    description = (
        "Today's industrial process heat demand (TWh a year) of a list of "
        "countries or a country per temperature band (below 100, 100-200, "
        "200-500, above 500 °C), from the app's dataset store, no run needed: "
        "one bar per band stacked by industrial sector (by=sector) or by "
        "country (by=country). Unset window sums the fork's default countries."
    )
    query_model = IndustryHeatQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:  # noqa: ARG002
        return store_files(_LAYER, "onwind", None).all()

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:  # noqa: ARG002
        assert isinstance(query, IndustryHeatQuery)  # noqa: S101
        files = store_files(_LAYER, "onwind", None)
        codes, label = windows.table_countries(query.window)
        table, missing = demand(files.data, codes)
        series = "sector" if query.by == "sector" else "country"
        shown = table.assign(band=table["band"].map(BANDS))
        if series == "country":
            shown = shown.assign(
                country=shown["country"].map(lambda c: COUNTRY_NAMES.get(c, c))
            )
        summed = shown.groupby(["band", series], as_index=False)["twh"].sum()
        if series == "sector":
            order = [s for s in SECTOR_STYLES if s in set(summed["sector"])]
            order += sorted(set(summed["sector"]) - set(order))
            styles = {
                s: SECTOR_STYLES.get(s, SECTOR_STYLES["Other industry"]) for s in order
            }
        else:
            order = sorted(set(summed["country"]))
            styles = {}
        rank = {s: i for i, s in enumerate(order)}
        dimension = _SECTOR if series == "sector" else series
        frame = (
            summed.assign(rank=summed[series].map(rank))
            .sort_values(["rank", "band"])
            .rename(columns={"twh": "value", series: dimension})
            .drop(columns="rank")
        )
        encoding = Encoding(x="band", series=dimension)
        categories = [name for key, name in BANDS.items() if key in set(table["band"])]
        drawn = bars(frame, encoding, _UNIT, stacked=True, categories=categories)
        notes = _notes(table, missing, label, files.settings)
        notes.append(f"{files.dataset} {files.version} from the app's dataset store")
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=_UNIT,
            notes=notes,
            carriers={
                s: CarrierStyle(color=c.color, nice_name=c.nice_name)
                for s, c in styles.items()
            },
            encoding=encoding,
            data=ChartData(
                columns=list(_COLUMNS),
                rows=[
                    [str(r.country), str(r.sector), str(r.band), round(float(r.twh), 3)]
                    for r in table.itertuples(index=False)
                ],
            ),
        )


def _notes(
    table: pd.DataFrame, missing: list[str], label: str, settings: dict[str, Any]
) -> list[str]:
    per_band = table.groupby("band")["twh"].sum()
    total = float(per_band.sum())
    priced = float(sum(per_band.get(b, 0.0) for b in _PRICED))
    notes = [f"{label}: {total:,.0f} TWh of process heat a year at today's production"]
    if total > 0:
        notes.append(
            f"{priced / total * 100:.0f}% of it above 100 °C, the bands whose supply "
            "the model chooses per band when industry heat is endogenous "
            "(heat pumps, electric and biomass boilers, gas, hydrogen); below "
            "100 °C is its low-temperature heat load"
        )
    notes.append(
        "JRC-IDEES energy per tonne of product split into bands by the Fleiter "
        "et al. (2025) process shares, times today's production; steel's heat "
        "stays inside its process routes and is not in the bands"
    )
    year = settings.get("industry.reference_year")
    if year:
        notes.append(f"production of {year} (industry.reference_year)")
    if settings.get("sector.industry_t.endogen") is False:
        notes.append(
            "the model ships with exogenous industry heat (sector.industry_t.endogen "
            "false): the bands are priced only when the study switches them on"
        )
    if missing:
        notes.append(f"no industrial production figure for {', '.join(missing)}")
    return notes


SOURCE = IndustryHeatSource()
