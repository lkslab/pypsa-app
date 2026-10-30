"""The `statistics` source: any statistics query, drawn as one of six forms."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, cast

from pypsa_app.backend.schemas.charts import (
    ChartSpec,
    DurationMarks,
    Encoding,
    StatisticsChartQuery,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.duration import duration
from pypsa_app.backend.services.charts.compilers.facets import facet_panels
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.currency import priced
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, assign_encoding
from pypsa_app.backend.services.charts.profile import is_mass_unit, record_profile
from pypsa_app.backend.services.charts.sectors import OTHER, SECTORS
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import STATIC_METRICS, StatisticsFrame, StatisticsQuery
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd
    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.axes import Drawn

NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'
# The query's chart knobs: read here, never handed to the engine.
_CHART_KNOBS: Final[set[str]] = {"fold", "marks"}
# Metrics in the buses' energy unit. pypsa names it for the energy balance
# alone, and only when the buses carry one; the chart names it for all four.
_FLOWS: Final = frozenset({"energy_balance", "supply", "withdrawal", "transmission"})
# What a bus without a unit carries by PyPSA's convention (pypsa-earth leaves
# `Bus.unit` blank): the axis can then step it to GWh or TWh.
ASSUMED_UNIT: Final = "MWh"
ASSUMED_NOTE: Final = "the buses carry no unit: MWh assumed, as PyPSA does"
MIXED_NOTE: Final = "the buses carry several units ({units}): read together as MWh"
SECTOR_FACET: Final = "sector"
"""A facet the engine lacks: the sector of each bus carrier, derived from the
record's profile, so a sector-coupled model's balance draws one panel per
sector with the flows between its bus carriers summed."""
# An area over more snapshots than this blurs into noise (a year at three
# hours is 2,920): the refusal names the step or window that thins it.
MAX_AREA_POINTS: Final = 1000
# An energy unit, as the buses carry it: the power unit of a time-resolved
# flow swaps `Wh` for `W` and keeps the prefix and whatever follows (`_el`).
_ENERGY_UNIT: Final = re.compile(r"^([kMGTP]?)Wh(.*)$")
# Time modes that leave a flow as power: raw dispatch, or its weighted mean.
_POWER_MODES: Final = frozenset({"none", "mean"})


def compute_encoded(
    params: StatisticsChartQuery,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    require_time: bool = False,
    facet: str | None = None,
    stacked: bool = False,
) -> tuple[StatisticsFrame, pd.DataFrame, Encoding, list[str]]:
    """Run the statistics query `params` names and encode its frame.

    `require_time` refuses a frame with no time column before encoding; `facet`
    names the column to split into panels; `stacked` says the form stacks its
    series, so a structural dimension takes x (see `assign_encoding`).
    """
    query = StatisticsQuery(
        networks=list(network_ids),
        **params.model_dump(exclude_unset=True, exclude=_CHART_KNOBS),
    )
    result = compute_statistics(query, records)
    if facet == SECTOR_FACET:
        result = _by_sector(result, records)
    if len(result.frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(result.frame), MAX_ROWS)
    if require_time and not set(TIME_COLUMNS) & set(result.frame.columns):
        raise ChartRenderError(NO_TIME_AXIS)
    frame, enc, notes = assign_encoding(
        result, query, facet=facet, fold=params.fold, stacked=stacked
    )
    return result, frame, enc, notes


def _by_sector(result: StatisticsFrame, records: Sequence[Path]) -> StatisticsFrame:
    """`result` with its `bus_carrier` column read as the sector of each bus
    carrier (the records' profiles name it) and the values summed within a
    sector, so what a sector passes between its own bus carriers (a
    distribution grid, a store's charge and discharge) nets to its losses."""
    data = result.frame
    if "bus_carrier" not in data.columns:
        msg = (
            f"facet {SECTOR_FACET!r} reads the sector off bus_carrier; "
            "add bus_carrier to groupby to facet by it"
        )
        raise ChartRenderError(msg)
    sector_of: dict[str, str] = {}
    for record in records:
        profile = record_profile(record)
        for b in profile.bus_carriers:
            sector_of.setdefault(b.name, profile.bus_sector(b.name))
    data = data.assign(
        **{SECTOR_FACET: data["bus_carrier"].astype(str).map(sector_of).fillna(OTHER)}
    ).drop(columns=["bus_carrier"])
    keys = [c for c in data.columns if c != "value"]
    data = data.groupby(keys, sort=False, as_index=False, observed=True)["value"].sum(
        min_count=1
    )
    dimensions = tuple(
        SECTOR_FACET if d == "bus_carrier" else d for d in result.dimensions
    )
    return StatisticsFrame(frame=data, unit=result.unit, dimensions=dimensions)


def power_unit(
    unit: str | None, params: StatisticsChartQuery, enc: Encoding
) -> str | None:
    """`unit` as a time-resolved flow carries it: the buses' energy unit names
    what a snapshot's dispatch adds up to over a step (`groupby_time` "sum",
    the flows' default), while "none" keeps the dispatch as it is and "mean"
    averages it, both power. Any other unit, or no time axis, passes through.
    """
    if unit is None or not enc.time or params.groupby_time not in _POWER_MODES:
        return unit
    match = _ENERGY_UNIT.match(unit.strip())
    if match is None:
        return unit
    prefix, rest = match.groups()
    return f"{prefix}W{rest}"


def check_area_points(form: str, frame: pd.DataFrame, enc: Encoding) -> None:
    """Refuse an area over more snapshots than a chart can show as bands."""
    if form != "area" or not enc.time or enc.x is None:
        return
    points = int(frame[enc.x].nunique())
    if points > MAX_AREA_POINTS:
        msg = (
            f"an area over {points:,} snapshots blurs into noise (at most "
            f'{MAX_AREA_POINTS:,}); average it with groupby_time "mean" and a '
            'step of "D" or "W", or cut a window of a week or two'
        )
        raise ChartRenderError(msg)


def _wanted(carriers: set[str], bus_carrier: str | list[str] | None) -> set[str]:
    """The bus carriers a `bus_carrier` filter selects, as the engine reads it:
    every one for none, a name or else a pattern, or a list of names."""
    if bus_carrier is None:
        return carriers
    if isinstance(bus_carrier, str):
        if bus_carrier in carriers:
            return {bus_carrier}
        return {c for c in carriers if re.search(bus_carrier, c)}
    return set(bus_carrier) & carriers


def _unit_text(unit: object) -> str:
    """A bus' unit, "" for none (pypsa's default reads "None")."""
    text = unit.strip() if isinstance(unit, str) else ""
    return "" if text == "None" else text


def flow_unit(
    metric: str,
    bus_carrier: str | list[str] | None,
    records: Sequence[Path],
) -> tuple[str | None, str | None]:
    """The unit of a flow `metric` over the buses `bus_carrier` selects, and a
    note on how it was read: their one unit when they share it; `ASSUMED_UNIT`
    when none carries a unit and none is a carbon bus (tonnes, not energy), or
    when they carry several energy units (MWh_el beside MWh_th: one energy);
    else None."""
    if metric not in _FLOWS:
        return None, None
    units: set[str] = set()
    for record in records:
        with record_sql(record) as sql:
            columns = sql.static_columns("Bus")
            unit = "unit" if "unit" in columns else "NULL"
            buses = sql.query(
                f"SELECT DISTINCT carrier, {unit} AS unit FROM {sql.static('Bus')}"  # noqa: S608 our own view
            )
        carriers = {str(c) for c in buses["carrier"].dropna()}
        wanted = _wanted(carriers, bus_carrier)
        if not wanted:
            return None, None
        profile = record_profile(record)
        if any(profile.bus_sector(c) == "Carbon" for c in wanted):
            return None, None
        picked = buses[buses["carrier"].astype(str).isin(wanted)]["unit"]
        units |= {_unit_text(u) for u in picked}
    if len(units) == 1:
        (one,) = units
        return (one, None) if one else (ASSUMED_UNIT, ASSUMED_NOTE)
    named = sorted(u for u in units if u)
    # several units, among them energy and no mass: one energy (a bus whose
    # "unit" is a label such as pypsa-eur's "land transport" reads along)
    if any(_ENERGY_UNIT.match(u) for u in named) and not any(
        is_mass_unit(u) for u in named
    ):
        return ASSUMED_UNIT, MIXED_NOTE.format(units=", ".join(named))
    return None, None


def _draw(
    form: str,
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    order: Sequence[str],
    marks: DurationMarks | None,
) -> Drawn:
    if enc.facet is not None:
        return facet_panels(
            frame,
            enc,
            unit,
            form,
            order=_panel_order(enc.facet, order),
            marks=marks,
            shared_axes=enc.facet != SECTOR_FACET,
        )
    if form in ("bar", "stacked_bar"):
        return bars(frame, enc, unit, stacked=form == "stacked_bar")
    if form in ("line", "area"):
        return lines(frame, enc, unit, area=form == "area")
    if form == "duration_curve":
        return duration(frame, enc, unit, marks=marks)
    return heatmap(frame, enc, unit)


def _panel_order(facet: str, networks: Sequence[str]) -> Sequence[str] | None:
    """Panels run in the networks' order on a network facet and in the sector
    order on a sector facet; first-seen otherwise."""
    if facet == "network":
        return networks
    if facet == SECTOR_FACET:
        return (*SECTORS, OTHER)
    return None


class StatisticsSource:
    """Statistics query, encoded by `assign_encoding`, drawn by one compiler."""

    name: Final = "statistics"
    description = (
        "Any statistic. Dimensions map to axes by one rule: time (or the first "
        "groupby column) on x, the next dimension as series; more than two is "
        "refused. A stacked_bar over several networks puts the networks on x, "
        "one stacked bar each. A time-resolved flow reads in power (MW) with "
        'groupby_time "none" or "mean", in energy per step when summed. A facet '
        "of sector (with bus_carrier in groupby) draws one panel per sector of "
        "the bus carriers, the flows within a sector summed."
    )
    query_model = StatisticsChartQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,
    ) -> ChartSpec:
        """Compute the statistic, encode its frame and draw it as `form`."""
        params = cast("StatisticsChartQuery", query)  # parse_definition validated it
        needs_time = FORMS["statistics"][form].needs_time
        if needs_time and params.metric in STATIC_METRICS:
            msg = (
                f"{params.metric} has no time axis; "
                "chart a time-resolved metric instead"
            )
            raise ChartRenderError(msg)
        if params.marks is not None and form != "duration_curve":
            msg = (
                f"marks: the {form} form draws no marks; they are the duration curve's"
            )
            raise ChartRenderError(msg)
        result, frame, enc, notes = compute_encoded(
            params,
            records,
            network_ids,
            require_time=needs_time,
            facet=facet,
            stacked=form == "stacked_bar",
        )
        check_area_points(form, frame, enc)
        # the engine reads a blank bus unit as "": no unit either
        unit = result.unit or None
        if unit is None:
            unit, note = flow_unit(params.metric, params.filters.bus_carrier, records)
            if note is not None:
                notes = [*notes, note]
        unit = priced(power_unit(unit, params, enc), records)
        drawn = _draw(form, frame, enc, unit, network_ids, params.marks)
        notes = [*notes, *drawn.notes]
        used = {
            str(v)
            for dim in (enc.x, enc.series, enc.facet)
            if dim == "carrier"
            for v in frame[dim].unique()
        }
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            carriers=carrier_styles(records, used),
            notes=notes,
            encoding=enc,
            data=chart_data(frame),
        )


SOURCE = StatisticsSource()
