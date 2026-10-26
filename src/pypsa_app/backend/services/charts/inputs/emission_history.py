"""The greenhouse gas emissions since 1990: the history a target is measured
against.

Reads `emission_history.csv` from the app's dataset store, the EEA inventory
(the fork's `eea_ghg_inventory`, 1990 to two years ago) summed per country,
year and sector, Great Britain from the older release the model's base year
reads (`ghg_emissions`, to 2018; the newer one has no UK). Draws the sum over
the window's countries as stacked areas by sector, LULUCF below zero where the
land removes more than it emits. International aviation and shipping lie
outside the national totals: they are counted in a note, not drawn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartData,
    ChartSpec,
    EmissionHistoryQuery,
    Encoding,
)
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.inputs import windows
from pypsa_app.backend.services.charts.inputs.files import store_files
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

__all__ = ["SECTOR_STYLES", "SOURCE", "EmissionHistorySource", "history"]

_DIMENSION: Final = "emission_sector"
_LAYER: Final = "emission_history"
# The drawn sectors bottom up, in the house categorical order where no sector
# colour fits (adjacent pairs pass the colour-vision checks).
SECTOR_STYLES: Final[dict[str, CarrierStyle]] = {
    name: CarrierStyle(color=color, nice_name=name)
    for name, color in (
        ("Energy industries", "#2563a6"),
        ("Manufacturing and construction", "#7d5bb3"),
        ("Industrial processes", "#b0409a"),
        ("Transport", "#e8772f"),
        ("Buildings", "#c0392b"),
        ("Agriculture", "#d9a92e"),
        ("Fugitive and other energy", "#0e8aa8"),
        ("Waste", "#8a8f00"),
        ("Other", "#8e8e8e"),
        ("LULUCF", "#1f9a7a"),
    )
}
_BUNKERS: Final = ("International aviation", "International shipping")
_LULUCF: Final = "LULUCF"
_UNITS: Final = {"ghg": "Mt CO2-eq", "co2": "Mt CO2"}
_GASES: Final = {"ghg": "greenhouse gases", "co2": "CO2"}
# The countries outside the EEA's reporting, as the notes name them.
_OUTSIDE: Final = "outside the EEA's reporting"
_LABEL_EVERY: Final = 5


def _axes(axis: Any) -> list[dict[str, Any]]:
    items = axis if isinstance(axis, list) else [axis]
    return [a for a in items if isinstance(a, dict)]


def _read(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_csv(path)
    except (OSError, ValueError) as exc:
        msg = f"{path.name} is not a table of emissions: {exc}"
        raise ChartRenderError(msg) from exc
    missing = {"country", "year", "gas", "sector", "mt"} - set(frame.columns)
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(sorted(missing))}"
        raise ChartRenderError(msg)
    return frame


class History:
    """The window's emissions by year and sector, and what the sum leaves out."""

    def __init__(
        self,
        table: pd.DataFrame,
        countries: tuple[str, ...],
        missing: list[str],
        short: dict[str, int],
    ) -> None:
        self.table = table
        """year, sector, mt: the drawn sectors summed over `countries`."""
        self.countries = countries
        self.missing = missing
        """Countries of the window the inventory has no figure for."""
        self.short = short
        """Countries left out of a sum because their data ends early, with
        their last year."""

    def total(self, year: int, *, lulucf: bool = False) -> float:
        """The national total of `year`: the bunkers outside, LULUCF too
        unless asked for."""
        part = self.table[
            (self.table["year"] == year) & ~self.table["sector"].isin(_BUNKERS)
        ]
        if not lulucf:
            part = part[part["sector"] != _LULUCF]
        return float(part["mt"].sum())


def history(path: Path, countries: tuple[str, ...], gas: str) -> History:
    """The emissions of `countries` of one gas scope, summed over them; a
    country whose data ends before the others' is left out of a sum of
    several (GB, to 2018), kept when it is the only one."""
    frame = _read(path)
    frame = frame[frame["gas"] == gas]
    held = [c for c in countries if c in set(frame["country"])]
    missing = [c for c in countries if c not in held]
    if not held:
        msg = f"the inventory has no figure for {', '.join(countries)}"
        raise ChartRenderError(msg)
    frame = frame[frame["country"].isin(held)]
    last = frame.groupby("country")["year"].max()
    latest = int(last.max())
    short = {c: int(y) for c, y in last.items() if y < latest and len(held) > 1}
    kept = [c for c in held if c not in short]
    frame = frame[frame["country"].isin(kept)]
    table = frame.groupby(["year", "sector"], as_index=False)["mt"].sum()
    return History(table, tuple(kept), missing, short)


class EmissionHistorySource:
    """The greenhouse gas emissions of the countries a study talks about."""

    name: Final = "emission_history"
    description = (
        "The greenhouse gas emissions of a list of countries or a country "
        "since 1990 (EEA inventory, Mt CO2-eq; gas=co2 for CO2 alone), by "
        "sector as stacked areas, from the app's dataset store, no run needed. "
        "Unset window sums the fork's default countries."
    )
    query_model = EmissionHistoryQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:  # noqa: ARG002
        return store_files(_LAYER, "onwind", None).all()

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:  # noqa: ARG002
        assert isinstance(query, EmissionHistoryQuery)  # noqa: S101
        files = store_files(_LAYER, "onwind", None)
        codes, label = windows.table_countries(query.window)
        found = history(files.data, codes, query.gas)
        drawn_rows = found.table[~found.table["sector"].isin(_BUNKERS)]
        order = [s for s in SECTOR_STYLES if s in set(drawn_rows["sector"])]
        frame = (
            drawn_rows.assign(
                rank=drawn_rows["sector"].map({s: i for i, s in enumerate(order)})
            )
            .dropna(subset=["rank"])
            .sort_values(["rank", "year"])
            .rename(columns={"sector": _DIMENSION, "mt": "value"})
        )
        frame["year"] = frame["year"].astype(int).astype(str)
        unit = _UNITS[query.gas]
        encoding = Encoding(x="year", series=_DIMENSION)
        years = sorted(int(y) for y in found.table["year"].unique())
        drawn = lines(
            frame, encoding, unit, area=True, categories=[str(y) for y in years]
        )
        # a label every five years: 35 of them collide
        for axis in _axes(drawn.option.get("xAxis")):
            axis.setdefault("axisLabel", {})["interval"] = _LABEL_EVERY - 1
        notes = _notes(found, query.gas, label, files.settings, unit)
        notes.append(f"{files.dataset} {files.version} from the app's dataset store")
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=notes,
            carriers={s: SECTOR_STYLES[s] for s in order},
            encoding=encoding,
            data=ChartData(
                columns=["year", "sector", "mt"],
                rows=[
                    [int(r.year), str(r.sector), round(float(r.mt), 3)]
                    for r in found.table.itertuples(index=False)
                ],
            ),
        )


def _notes(
    found: History, gas: str, label: str, settings: dict, unit: str
) -> list[str]:
    years = sorted(int(y) for y in found.table["year"].unique())
    first, last = years[0], years[-1]
    start, end = found.total(first), found.total(last)
    change = (end / start - 1) * 100 if start else 0.0
    notes = [
        (
            f"{label}, {_GASES[gas]} without LULUCF: {start:,.0f} {unit} in "
            f"{first}, {end:,.0f} in {last} ({change:+.0f}%)"
        )
    ]
    net = found.total(last, lulucf=True)
    if net != end:
        notes.append(f"with LULUCF {net:,.0f} {unit} in {last}")
    bunkers = found.table[
        (found.table["year"] == last) & found.table["sector"].isin(_BUNKERS)
    ]["mt"].sum()
    if bunkers > 0:
        notes.append(
            f"international aviation and shipping, outside the national totals, "
            f"not drawn: {bunkers:,.0f} {unit} in {last}"
        )
    for country, year in sorted(found.short.items()):
        notes.append(
            f"{country} left out of the sum: its inventory ends in {year} (the "
            "EEA's newer releases have no UK)"
        )
    if found.missing:
        notes.append(f"no inventory for {', '.join(found.missing)} ({_OUTSIDE})")
    scope = settings.get("co2_budget.emissions_scope")
    base = settings.get("energy.base_emissions_year")
    if scope and base:
        notes.append(
            f"the model's emission cap counts {scope} against {base} "
            "(co2_budget.emissions_scope, energy.base_emissions_year), its "
            "base year from the EEA's 2020 release"
        )
    return notes


SOURCE = EmissionHistorySource()
