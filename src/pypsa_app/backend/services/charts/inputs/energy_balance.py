"""The final energy use by sector and carrier: what the countries consume today.

Reads `energy_balance_summary.csv` from the app's dataset store, the Eurostat
energy balances the fork's `build_eurostat_balances` writes (TWh), summed per
country, year, sector (industry, households, services, road, rail, ...) and
carrier (electricity, heat, gas, oil, solid fossil, bioenergy, ambient and
solar heat, the rest). One bar per sector, or per country, stacked by carrier,
for one year summed over the window's countries. Non-energy use (feedstocks)
and the international bunkers are not final energy use and are not drawn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartData,
    ChartSpec,
    Encoding,
    EnergyBalanceQuery,
)
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.inputs import windows
from pypsa_app.backend.services.charts.inputs.files import store_files
from pypsa_app.backend.services.charts.inputs.shapes import COUNTRY_NAMES
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

__all__ = ["CARRIER_STYLES", "SOURCE", "EnergyBalanceSource", "balance"]

_DIMENSION: Final = "energy_carrier"
_LAYER: Final = "energy_balance"
_UNIT: Final = "TWh"
# The carriers bottom up, in the app's carrier colours.
CARRIER_STYLES: Final[dict[str, CarrierStyle]] = {
    name: CarrierStyle(color=color, nice_name=name)
    for name, color in (
        ("Electricity", "#110d63"),
        ("Heat", "#cc1f1f"),
        ("Natural gas", "#e05b09"),
        ("Oil", "#c9c9c9"),
        ("Coal and other solid fossil", "#545454"),
        ("Bioenergy", "#baa741"),
        ("Ambient, solar and geothermal heat", "#ffbf2b"),
        ("Other", "#9a7fb0"),
    )
}
# Not in the Eurostat balances, and where the model reads them instead.
_NOT_IN_EUROSTAT: Final = {"CH": "the model reads the Swiss BFE balances"}
# A year holds a whole balance from this share of the country's median on.
_WHOLE: Final = 0.5


def _read(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_csv(path)
    except (OSError, ValueError) as exc:
        msg = f"{path.name} is not a table of energy balances: {exc}"
        raise ChartRenderError(msg) from exc
    missing = {"country", "year", "sector", "carrier", "twh"} - set(frame.columns)
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(sorted(missing))}"
        raise ChartRenderError(msg)
    return frame


class Balance:
    """One year's final energy use of the window's countries."""

    def __init__(
        self,
        table: pd.DataFrame,
        year: int,
        missing: list[str],
        latest: int,
        last_full: dict[str, int],
    ) -> None:
        self.table = table
        """country, sector, carrier, twh of `year`."""
        self.year = year
        self.missing = missing
        """Countries of the window with no balance for `year`."""
        self.latest = latest
        self.last_full = last_full
        """Each country's last year with a whole balance."""


def _full_years(frame: pd.DataFrame) -> pd.Series:
    """Whether each (country, year) holds a whole balance: Eurostat carries a
    stub on after a country stops reporting (GB after 2019, UA after 2020:
    a few TWh of filled-in aviation), under half its usual total."""
    totals = frame.groupby(["country", "year"])["twh"].sum()
    usual = totals.groupby(level="country").transform("median")
    return totals >= _WHOLE * usual


def balance(path: Path, countries: tuple[str, ...], year: int | None) -> Balance:
    """The final energy use of `countries` in `year`; unset, the latest year
    in which most of them have a whole balance. A country without one that
    year is left out and named."""
    frame = _read(path)
    frame = frame[frame["country"].isin(countries)]
    if frame.empty:
        msg = f"the Eurostat balances have no figure for {', '.join(countries)}"
        raise ChartRenderError(msg)
    full = _full_years(frame)
    held = full[full]
    last_full = {
        str(c): int(y)
        for c, y in held.reset_index().groupby("country")["year"].max().items()
    }
    latest = int(held.index.get_level_values("year").max())
    if year is None:
        counts = held.groupby(level="year").size()
        chosen = int(counts[counts >= counts.max() / 2].index.max())
    else:
        chosen = year
    whole = {c for c, y in held.index if y == chosen}
    part = frame[(frame["year"] == chosen) & frame["country"].isin(whole)]
    if part.empty:
        first = int(frame["year"].min())
        msg = f"the Eurostat balances run from {first} to {latest}, not {chosen}"
        raise ChartRenderError(msg)
    missing = [c for c in countries if c not in whole]
    return Balance(part, chosen, missing, latest, last_full)


class EnergyBalanceSource:
    """The final energy use of the countries a study talks about."""

    name: Final = "energy_balance"
    description = (
        "The final energy use (TWh, Eurostat energy balances) of a list of "
        "countries or a country in one year, from the app's dataset store, no "
        "run needed: one bar per sector (by=sector) or per country "
        "(by=country), stacked by carrier. Unset year takes the latest; unset "
        "window sums the fork's default countries."
    )
    query_model = EnergyBalanceQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:  # noqa: ARG002
        return store_files(_LAYER, "onwind", None).all()

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:  # noqa: ARG002
        assert isinstance(query, EnergyBalanceQuery)  # noqa: S101
        files = store_files(_LAYER, "onwind", None)
        codes, label = windows.table_countries(query.window)
        found = balance(files.data, codes, query.year)
        x = "sector" if query.by == "sector" else "country"
        table = found.table
        if x == "country":
            table = table.assign(
                country=table["country"].map(lambda c: COUNTRY_NAMES.get(c, c))
            )
        summed = table.groupby([x, "carrier"], as_index=False)["twh"].sum()
        order = [c for c in CARRIER_STYLES if c in set(summed["carrier"])]
        rank = {c: i for i, c in enumerate(order)}
        frame = (
            summed[summed["carrier"].isin(rank)]
            .assign(rank=summed["carrier"].map(rank))
            .sort_values(["rank", x])
            .rename(columns={"carrier": _DIMENSION, "twh": "value"})
            .drop(columns="rank")
        )
        encoding = Encoding(x=x, series=_DIMENSION)
        drawn = bars(frame, encoding, _UNIT, stacked=True)
        notes = _notes(found, label, files.settings)
        notes.append(f"{files.dataset} {files.version} from the app's dataset store")
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=_UNIT,
            notes=notes,
            carriers={c: CARRIER_STYLES[c] for c in order},
            encoding=encoding,
            data=ChartData(
                columns=["country", "sector", "carrier", "twh"],
                rows=[
                    [str(r.country), str(r.sector), str(r.carrier), round(r.twh, 3)]
                    for r in found.table.itertuples(index=False)
                ],
            ),
        )


def _notes(found: Balance, label: str, settings: dict) -> list[str]:
    table = found.table
    total = float(table["twh"].sum())
    notes = [f"{label}, {found.year}: {total:,.0f} TWh final energy use"]
    electricity = float(table.loc[table["carrier"] == "Electricity", "twh"].sum())
    if total > 0:
        notes.append(f"electricity {electricity / total * 100:.0f}% of it")
    notes.append(
        "non-energy use (feedstocks) and the international aviation and "
        "shipping bunkers are not final energy use and are left out"
    )
    if found.year < found.latest:
        notes.append(f"the balances run to {found.latest}")
    ended = [c for c in found.missing if c in found.last_full]
    if ended:
        notes.append(
            f"no Eurostat balance in {found.year}, left out: "
            + ", ".join(f"{c} (last {found.last_full[c]})" for c in ended)
        )
    plain = [
        c
        for c in found.missing
        if c not in _NOT_IN_EUROSTAT and c not in found.last_full
    ]
    if plain:
        notes.append(f"no Eurostat balance for {', '.join(plain)}")
    notes.extend(
        f"no Eurostat balance for {c}: {_NOT_IN_EUROSTAT[c]}"
        for c in found.missing
        if c in _NOT_IN_EUROSTAT
    )
    year = settings.get("energy.energy_totals_year")
    if year:
        notes.append(
            f"the model takes its demand from the balances of {year} "
            "(energy.energy_totals_year)"
        )
    return notes


SOURCE = EnergyBalanceSource()
