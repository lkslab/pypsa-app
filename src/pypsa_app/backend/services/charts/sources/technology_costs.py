"""The `technology_costs` source: what technology-data says a few comparable
technologies of one network cost.

The network's carriers are mapped onto technology-data rows by the technology
table (`technology_table.json`) and grouped into the families it compares. One
family is drawn: the query's, else the one with the largest capital cost in
the network. Its reference row comes first, then the network's other rows by
capital cost, cut at `n`, then any `technologies` the query adds (refused when
another family's or priced in another unit).

Each row gives five measures, one panel each, every number from the cost
table of the network's horizon (snapped to the tables' five-year steps):

- investment per kW of the family's output: a unit priced per kW of the row's
  input is divided by its efficiency, a unit that is no cost per capacity
  (solar thermal's per 1000 m2) is not drawn;
- fixed O&M, the investment's yearly share;
- running cost per MWh out: the input's price over the efficiency plus the
  variable O&M; an input the table prices nowhere (electricity, hydrogen) is
  the run's to price and left out, said in a note;
- efficiency;
- CO2 on site: the input's CO2 intensity over the efficiency, less what is
  captured; biogenic inputs count none.

A measure no row has is dropped. This is a paradigm-2 chart: the family is
what the decision model may choose (`catalogue.Plot.decides`), by the ranker
before the chart is drawn; render itself reads no model. The table is
reviewed per technology-data version, so a pin moving to another version is
refused until the table follows (and with it the engine salt).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, cast

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartSpec,
    Encoding,
    TechnologyCostsQuery,
)
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.compare import panelled
from pypsa_app.backend.services.charts.inputs.files import dataset_files
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data
from pypsa_app.backend.services.charts.technology_table import (
    TechnologyTable,
    capacity_unit,
    technology_table,
)
from pypsa_app.backend.services.datasets.registry import COST_YEARS

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.technology_table import (
        Family,
        TechnologyRow,
    )

__all__ = [
    "SOURCE",
    "TechnologyCostsSource",
    "draw",
    "named_family",
    "read_costs",
    "with_added",
    "year_for",
]

# The year drawn when the network names no planning horizon.
DEFAULT_YEAR: Final = 2030
# Inputs whose CO2 the model counts as taken up again by growth.
BIOGENIC: Final = frozenset({"solid biomass", "biogas"})
LEGACY: Final = "old pypsa cost assumptions"
_COLUMNS: Final = 3
# (measure id, panel title, unit)
_MEASURES: Final = (
    ("investment", "Investment", "EUR/kW"),
    ("fixed", "Fixed O&M", "EUR/kW/a"),
    ("running", "Running cost", "EUR/MWh"),
    ("efficiency", "Efficiency", "MWh/MWh"),
    ("co2", "CO2 on site", "t/MWh"),
)

Params = dict[str, tuple[float, str, str, str]]
"""A row's parameters: (value, unit, source, description)."""


@dataclass
class Measured:
    """One row's five measures (None: not given, or not drawable) and the
    notes its numbers carry."""

    row: str
    investment: float | None = None
    fixed: float | None = None
    running: float | None = None
    efficiency: float | None = None
    co2: float | None = None
    unpriced: str | None = None
    """The input no table prices, left out of the running cost."""
    notes: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    legacy: bool = False


def year_for(
    query: TechnologyCostsQuery,
    horizon: int | None,
    *,
    missing: str = "the network names no planning horizon",
) -> tuple[int, str | None]:
    """The cost table's year, snapped to the five-year steps, and the note
    when neither the query nor the horizon named one (`missing` says which)."""
    if query.year is not None:
        wanted, why = query.year, None
    elif horizon is not None:
        wanted, why = horizon, None
    else:
        wanted = DEFAULT_YEAR
        why = f"{missing}: technology-data's {DEFAULT_YEAR} table shown"
    year = min(COST_YEARS, key=lambda y: (abs(y - wanted), y))
    return year, why


def read_costs(table: TechnologyTable, year: int) -> dict[str, Params]:
    """The pinned cost table of `year`, by row then parameter; refused when
    the pin reads another technology-data version than the table was
    reviewed for."""
    files = dataset_files("costs")
    if files.version != table.version:
        msg = (
            f"the technology table was reviewed for technology-data "
            f"{table.version}; the pinned workflow reads {files.version}"
        )
        raise ChartRenderError(msg)
    return _read_costs(files.all(), year)


def _read_costs(files: Sequence[Path], year: int) -> dict[str, Params]:
    name = f"costs_{year}.csv"
    path = next((f for f in files if f.name == name), None)
    if path is None:  # pragma: no cover - COST_YEARS names the dataset's files
        msg = f"the cost tables hold no {name}"
        raise ChartRenderError(msg)
    frame = pd.read_csv(path)
    out: dict[str, Params] = {}
    for tech, param, value, unit, source, note in zip(
        frame["technology"],
        frame["parameter"],
        frame["value"],
        frame["unit"],
        frame["source"],
        frame["further description"],
        strict=True,
    ):
        out.setdefault(str(tech), {})[str(param)] = (
            float(value),
            str(unit),
            "" if pd.isna(source) else str(source),
            "" if pd.isna(note) else str(note).strip(),
        )
    return out


def _source(param: tuple[float, str, str, str]) -> str:
    _, unit, source, note = param
    return f"{source} ({note})" if note else source or unit


def _investment(
    out: Measured,
    params: Params,
    table: TechnologyTable,
    entry: TechnologyRow,
    output: str,
) -> None:
    """Investment and fixed O&M per kW of `output`, or a note why not."""
    invest = params.get("investment")
    if invest is None:
        return
    out.sources["investment"] = _source(invest)
    unit = capacity_unit(invest[1], table.unit_aliases)
    if unit is None:
        out.notes.append(f"{out.row} is priced in {invest[1]}, not per kW")
        return
    if unit.alias is not None:
        out.notes.append(
            f"{out.row}: the source gives {invest[1]}, read as {unit.alias}"
        )
    value = invest[0] * unit.scale
    if unit.carrier is not None and unit.carrier == entry.input:
        if out.efficiency is None:
            return
        value /= out.efficiency
        out.notes.append(
            f"{out.row}: priced per kW of {entry.input} in, drawn per kW of "
            f"{output} out"
        )
    out.investment = value
    fom = params.get("FOM")
    if fom is not None:
        out.fixed = fom[0] / 100 * value
        out.sources["fixed"] = _source(fom)


def _running(
    out: Measured, params: Params, supply: Params, entry: TechnologyRow
) -> None:
    """The variable O&M plus the input's price over the efficiency; an input
    no table prices is the run's, and leaves the running cost undrawn unless
    there is O&M to show."""
    vom = params.get("VOM")
    running = vom[0] if vom else 0.0
    if vom:
        out.sources["running"] = _source(vom)
    if entry.input is None:
        out.running = running
        return
    fuel = params.get("fuel") or supply.get("fuel")
    if fuel is None:
        out.unpriced = entry.input
        out.running = running if running > 0 else None
        return
    if out.efficiency is not None:
        running += fuel[0] / out.efficiency
        out.sources["running"] = _source(fuel)
        out.running = running


def _co2(out: Measured, params: Params, supply: Params, entry: TechnologyRow) -> None:
    """The input's CO2 intensity over the efficiency, less what is captured;
    nothing for a row that burns nothing or burns biomass."""
    out.co2 = 0.0
    if entry.input is None or entry.input in BIOGENIC:
        return
    intensity = params.get("CO2 intensity") or supply.get("CO2 intensity")
    if intensity is None or out.efficiency is None:
        return
    capture = params.get("capture_rate") or params.get("capture rate")
    kept = 1 - (capture[0] if capture else 0.0)
    out.co2 = intensity[0] / out.efficiency * kept
    out.sources["co2"] = _source(intensity)


def measure(row: str, costs: dict[str, Params], table: TechnologyTable) -> Measured:
    """The five measures of one technology-data row, per its family's output."""
    params = costs.get(row, {})
    entry = table.rows[row]
    supply = costs.get(entry.input or "", {})
    out = Measured(row=row)
    out.legacy = any(LEGACY in p[3] for k, p in params.items() if k != "discount rate")
    efficiency = params.get("efficiency")
    if efficiency is not None and efficiency[0] > 0:
        out.efficiency = efficiency[0]
        out.sources["efficiency"] = _source(efficiency)
    _investment(out, params, table, entry, table.families[entry.family].output)
    _running(out, params, supply, entry)
    _co2(out, params, supply, entry)
    return out


def _capex_by_row(
    records: Sequence[Path], network_ids: Sequence[str], table: TechnologyTable
) -> dict[str, float]:
    """Each row's capital cost in the network, its carriers' summed; empty
    when the network has none to read (unsolved)."""
    try:
        frame, _ = pair_frame(
            "capex", ("carrier",), records, network_ids, allow_empty=True
        )
    except ChartRenderError:
        return {}
    out: dict[str, float] = {}
    for carrier, value in zip(frame["carrier"], frame["value"], strict=True):
        row = table.row_of(str(carrier))
        if row is not None and pd.notna(value):
            out[row] = out.get(row, 0.0) + float(value)
    return out


def named_family(family: str, table: TechnologyTable) -> Family:
    """The table's family `family`, or a refusal naming the families."""
    if family not in table.families:
        msg = (
            f"no technology family {family}; the families are "
            f"{', '.join(table.families)}"
        )
        raise ChartRenderError(msg)
    return table.families[family]


def _pick_family(
    query: TechnologyCostsQuery,
    found: dict[str, list[str]],
    capex: dict[str, float],
    table: TechnologyTable,
) -> Family:
    comparable = {k: v for k, v in found.items() if len(v) >= 2}  # noqa: PLR2004
    if query.family is not None:
        named_family(query.family, table)
        if query.family not in found and not query.technologies:
            msg = f"the network has no technology of {query.family}"
            raise ChartRenderError(msg)
        return table.families[query.family]
    if not comparable:
        msg = (
            "the network has no two technologies of one family to compare "
            f"({', '.join(table.families)})"
        )
        raise ChartRenderError(msg)
    best = max(
        comparable,
        key=lambda k: (
            sum(capex.get(r, 0.0) for r in comparable[k]),
            len(comparable[k]),
        ),
    )
    return table.families[best]


def _pick_rows(
    query: TechnologyCostsQuery,
    family: Family,
    found: dict[str, list[str]],
    capex: dict[str, float],
    costs: dict[str, Params],
    table: TechnologyTable,
) -> list[str]:
    own = [r for r in found.get(family.id, []) if r in costs]
    reference = query.reference or family.reference
    ranked = sorted(own, key=lambda r: -capex.get(r, 0.0))
    rows = [reference] if reference in own or query.reference else []
    rows += [r for r in ranked if r not in rows][: max(query.n - len(rows), 0)]
    rows = with_added(rows, query, family, costs, table)
    if len(rows) < 2:  # noqa: PLR2004
        msg = f"the network has fewer than two technologies of {family.id}"
        raise ChartRenderError(msg)
    return rows


def with_added(
    rows: list[str],
    query: TechnologyCostsQuery,
    family: Family,
    costs: dict[str, Params],
    table: TechnologyTable,
) -> list[str]:
    """`rows` with the query's `technologies` appended, each refused when no
    row of the table, of another family or missing from the cost table; a
    `reference` the cost table lacks is refused too."""
    rows = list(rows)
    for extra in query.technologies or []:
        entry = table.rows.get(extra)
        if entry is None or extra not in costs:
            msg = f"{extra} is no technology-data row the cost chart compares"
            raise ChartRenderError(msg)
        if entry.family != family.id:
            msg = (
                f"{extra} is compared in {entry.family}, not {family.id}: "
                "its costs are per kW of another output"
            )
            raise ChartRenderError(msg)
        if extra not in rows:
            rows.append(extra)
    if query.reference is not None and query.reference not in costs:
        msg = f"{query.reference} is no technology-data row"
        raise ChartRenderError(msg)
    return rows


TIMES: Final = "\u00d7"


def _times(ratio: float) -> str:
    if ratio >= 10:  # noqa: PLR2004
        return f"{ratio:.0f}{TIMES}"
    return f"{ratio:.1f}{TIMES}" if ratio >= 1 else f"{ratio:.2f}{TIMES}"


def gist(measured: Sequence[Measured]) -> str:
    """`"To build, against X: a 2.9x, b 0.34x. Only X emits on site."`, with
    the multiplication sign."""
    ref = measured[0]
    parts: list[str] = []
    base = ref.investment
    ratios = [
        f"{m.row} {_times(m.investment / base)}"
        for m in measured[1:]
        if base and m.investment is not None
    ]
    if ratios:
        parts.append(f"To build, against {ref.row}: {', '.join(ratios)}.")
    emitters = [m for m in measured if m.co2]
    if not emitters:
        parts.append("None burns a fuel on site.")
    elif len(emitters) == 1:
        parts.append(f"Only {emitters[0].row} emits on site.")
    else:
        top = max(emitters, key=lambda m: m.co2 or 0.0)
        parts.append(f"{top.row[0].upper()}{top.row[1:]} emits the most on site.")
    return " ".join(parts)


class TechnologyCostsSource:
    """A family of the network's technologies, compared on technology-data."""

    name: Final = "technology_costs"
    description = (
        "What technology-data says a few comparable technologies of one network "
        "cost: investment and fixed O&M per kW out, running cost per MWh out, "
        "efficiency and CO2 on site. One family at a time (building_heat, "
        "district_heat, hydrogen_supply, firm_power, wind_solar, "
        "synthetic_fuels, industry_steam, industry_firing); `technologies` adds "
        "rows of the same family."
    )
    query_model = TechnologyCostsQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Pick the family and rows, measure them and draw one panel each."""
        params = cast("TechnologyCostsQuery", query)
        table = technology_table()
        profile = record_profile(records[0])
        year, year_note = year_for(params, profile.horizon)
        costs = read_costs(table, year)
        found = table.found(profile.carriers)
        capex = _capex_by_row(records, network_ids, table)
        family = _pick_family(params, found, capex, table)
        rows = _pick_rows(params, family, found, capex, costs, table)
        return draw(
            self.name,
            form,
            family,
            rows,
            costs,
            table,
            year=year,
            year_note=year_note,
            styles=_styles(records, rows, profile.carriers, table),
        )


def draw(  # noqa: PLR0913 - the chart's whole input, named
    source: str,
    form: str,
    family: Family,
    rows: Sequence[str],
    costs: dict[str, Params],
    table: TechnologyTable,
    *,
    year: int,
    year_note: str | None,
    styles: dict[str, CarrierStyle],
) -> ChartSpec:
    """Measure `rows` of `family` on the cost table of `year` and draw one
    panel per measure, with the gist and the notes."""
    measured = [measure(r, costs, table) for r in rows]

    records_frame: list[dict[str, object]] = []
    panels = []
    for key, title, unit in _MEASURES:
        values = [(m.row, getattr(m, key)) for m in measured]
        if all(v is None for _, v in values) or (
            key == "co2" and not any(v for _, v in values)
        ):
            continue
        frame = pd.DataFrame(
            [{"carrier": r, "value": v} for r, v in values if v is not None]
        )
        drawn = bars(
            frame,
            Encoding(x="carrier"),
            unit,
            stacked=False,
            categories=list(rows),
        )
        panels.append((f"{title} ({unit})", drawn))
        records_frame.extend(
            {
                "technology": m.row,
                "measure": title,
                "value": getattr(m, key),
                "unit": unit,
                "source": m.sources.get(key, ""),
            }
            for m in measured
        )
    drawn = panelled(panels, "measure", columns=_COLUMNS)

    notes = [gist(measured)]
    for m in measured:
        notes.extend(m.notes)
    unpriced = sorted({m.unpriced for m in measured if m.unpriced})
    if unpriced:
        notes.append(
            f"{', '.join(unpriced)} has no price in the cost table: the run "
            "sets it, so the running cost leaves it out"
        )
    legacy = [m.row for m in measured if m.legacy]
    if legacy:
        notes.append(
            f"{', '.join(legacy)}: from older PyPSA cost assumptions, with no "
            "catalogue behind them"
        )
    if family.note:
        notes.append(family.note)
    if year_note:
        notes.append(year_note)
    notes.append(
        f"{family.title}: technology-data {table.version}, costs_{year}.csv, "
        "as the cost table gives them, not the run's processed costs"
    )
    notes.extend(drawn.notes)
    return ChartSpec(
        source=source,
        form=form,
        option=drawn.option,
        height=drawn.height,
        unit=None,
        notes=notes,
        carriers=styles,
        data=chart_data(pd.DataFrame(records_frame)),
    )


def _styles(
    records: Sequence[Path],
    rows: Sequence[str],
    carriers: Sequence[str],
    table: TechnologyTable,
) -> dict[str, CarrierStyle]:
    """Each row's colour: the record's for the first of its carriers."""
    first: dict[str, str] = {}
    for carrier in carriers:
        row = table.row_of(carrier)
        if row is not None and row in rows and row not in first:
            first[row] = carrier
    declared = carrier_styles(records, set(first.values()))
    return {
        row: CarrierStyle(color=declared[carrier].color)
        for row, carrier in first.items()
        if carrier in declared and declared[carrier].color
    }


SOURCE = TechnologyCostsSource()
