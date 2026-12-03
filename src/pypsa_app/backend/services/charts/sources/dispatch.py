"""The `dispatch` source: one carrier's storage or generator power over time."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    DispatchChart,
    Encoding,
    ReferenceLine,
    SeriesSpec,
    TableData,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.quantity import format_number, format_quantity
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import (
    StatisticsFilters,
    StatisticsQuery,
    compute_statistics,
    open_record,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import DispatchQuery
    from pypsa_app.backend.services.charts.bind import Bound
    from recordstats import RecordReader, SnapshotWindow

Form = Literal["storage", "generator"]

MAX_CANDIDATES: Final = 12
STORAGE_COMPONENTS: Final = ["Store", "StorageUnit"]
GENERATOR_COMPONENTS: Final = ["Generator"]
DEFAULT_POWER_UNIT: Final = "MW"
DEFAULT_ENERGY_UNIT: Final = "MWh"
HOURS_PER_DAY: Final = 24.0
DISCHARGE: Final = "Discharge"
CHARGE: Final = "Charge"
STATE_OF_CHARGE: Final = "State of charge"


def _statistic(
    records: Sequence[Path],
    metric: str,
    *,
    carrier: str | None,
    components: list[str],
    window: SnapshotWindow | None,
    time: Literal["none", "sum"],
) -> pd.DataFrame:
    """The `metric` rows of `components`, grouped by carrier, as a frame."""
    query = StatisticsQuery(
        metric=metric,  # ty: ignore[invalid-argument-type]
        networks=["n"],
        groupby=["carrier"],
        drop_zero=False,
        groupby_time=time,
        window=window,
        filters=StatisticsFilters(carrier=carrier, components=components),
    )
    return compute_statistics(query, records).frame


def _candidates(reader: RecordReader, form: Form) -> tuple[str, ...]:
    if form == "generator":
        return reader.asset_carriers("Generator")
    return tuple(
        sorted(
            {
                *reader.asset_carriers("Store", energy_only=True),
                *reader.asset_carriers("StorageUnit", energy_only=True),
            }
        )
    )


def _require_flat_solved(reader: RecordReader) -> None:
    if not reader.has_results:
        msg = "the network is not solved; dispatch needs results"
        raise UnprocessableError(msg)
    if reader.meta.multi_period or reader.meta.stochastic:
        msg = "dispatch draws single-period, deterministic networks only"
        raise UnprocessableError(msg)
    if not reader.snapshot_is_timestamp:
        msg = "the snapshots carry no timestamps; dispatch needs a time axis"
        raise UnprocessableError(msg)


def _capacity_of(
    records: Sequence[Path],
    carrier: str,
    components: list[str],
    *,
    storage: bool = False,
) -> tuple[float | None, str | None]:
    """The optimal capacity of `carrier` over `components` and its unit, `None` at
    or below zero.
    """
    query = StatisticsQuery(
        metric="optimal_capacity",
        networks=["n"],
        groupby=["carrier"],
        drop_zero=False,
        storage=storage,
        filters=StatisticsFilters(carrier=carrier, components=components),
    )
    result = compute_statistics(query, records)
    value = clean_float(result.frame["value"].sum(skipna=True, min_count=1))
    return (value if value is not None and value > 0 else None), result.unit


def _pick_carrier(
    records: Sequence[Path],
    candidates: tuple[str, ...],
    form: Form,
    window: SnapshotWindow | None,
) -> str:
    """The candidate that supplies most (generators) or cycles most (storage),
    ties fall to the larger capacity.
    """
    components = GENERATOR_COMPONENTS if form == "generator" else STORAGE_COMPONENTS

    def totals(metric: str) -> pd.Series:
        frame = _statistic(
            records,
            metric,
            carrier=None,
            components=components,
            window=window,
            time="sum",
        )
        grouped = frame.groupby("carrier")["value"].sum()
        return grouped.reindex(list(candidates)).fillna(0.0)

    supply = totals("supply")
    score = (
        supply
        if form == "generator"
        else pd.concat([supply, totals("withdrawal")], axis=1).min(axis=1)
    )
    capacity_query = StatisticsQuery(
        metric="optimal_capacity",
        networks=["n"],
        groupby=["carrier"],
        drop_zero=False,
        storage=form == "storage",
        filters=StatisticsFilters(components=components),
    )
    capacity_frame = compute_statistics(capacity_query, records).frame
    capacities = (
        capacity_frame.groupby("carrier")["value"]
        .sum(min_count=1)
        .reindex(list(candidates))
        .clip(lower=0.0)
        .fillna(0.0)
    )
    ranked = pd.DataFrame({"score": score, "capacity": capacities}).reset_index()
    ranked = ranked.sort_values(
        ["score", "capacity", "carrier"], ascending=[False, False, True], kind="stable"
    )
    return str(ranked["carrier"].iloc[0])


def _power(
    records: Sequence[Path], carrier: str, form: Form, window: SnapshotWindow | None
) -> tuple[list[pd.Timestamp], pd.Series, pd.Series]:
    """Snapshots, supply and withdrawal per snapshot, summed over the members."""
    components = GENERATOR_COMPONENTS if form == "generator" else STORAGE_COMPONENTS
    series: list[pd.Series] = []
    for metric in ("supply", "withdrawal"):
        frame = _statistic(
            records,
            metric,
            carrier=carrier,
            components=components,
            window=window,
            time="none",
        )
        frame["snapshot"] = pd.to_datetime(frame["snapshot"])
        series.append(frame.groupby("snapshot")["value"].sum(min_count=1))
    supply, withdrawal = series
    index = supply.index.union(withdrawal.index)
    return (
        list(index),
        supply.reindex(index),
        withdrawal.reindex(index),
    )


def _state_of_charge(
    reader: RecordReader,
    carrier: str,
    snapshots: list[pd.Timestamp],
    window: SnapshotWindow | None,
) -> list[float | None]:
    """The state of charge of the carrier's members, summed into one series."""
    start: datetime | None = window.start if window else None
    end: datetime | None = window.end if window else None
    total = pd.Series(float("nan"), index=pd.Index(snapshots))
    parts: list[pd.Series] = []
    for component, attribute in (("StorageUnit", "state_of_charge"), ("Store", "e")):
        if carrier not in reader.asset_carriers(component):
            continue
        members = reader.static(component, ["carrier"])
        wanted = set(members.loc[members["carrier"] == carrier, "name"])
        read = reader.attribute_values(
            component, attribute, step="snapshot", start=start, end=end
        )
        if read.steps is None:
            continue
        keep = [j for j, name in enumerate(read.members) if name in wanted]
        frame = pd.DataFrame(read.values, dtype="float64").iloc[:, keep]
        # Energy attributes are sums over the step, so divide the weighting back out.
        frame = frame.div(pd.Series(read.steps.weight), axis=0)
        frame.index = pd.to_datetime(read.steps.start)
        parts.append(frame.sum(axis=1, min_count=1))
    if parts:
        total = pd.concat(parts, axis=1).sum(axis=1, min_count=1)
        total = total.reindex(pd.Index(snapshots))
    return [clean_float(v) for v in total]


def _clean(series: pd.Series, *, negate: bool = False) -> list[float | None]:
    out = [clean_float(v) for v in series]
    if negate:
        return [None if v is None else -v for v in out]
    return out


def _step_hours(snapshots: list[pd.Timestamp]) -> float | None:
    if len(snapshots) < 2:  # noqa: PLR2004
        return None
    gaps = pd.Series(snapshots).diff().dropna()
    return float(gaps.median().total_seconds() / 3600.0)


def _span_note(snapshots: list[pd.Timestamp]) -> tuple[str, str] | None:
    """The shipped window as `("365", "3-hourly")`."""
    hours = _step_hours(snapshots)
    if hours is None:
        return None
    days = hours * len(snapshots) / HOURS_PER_DAY
    return format_number(days), f"{format_number(hours)}-hourly"


def _readout(
    form: Form,
    carrier: str,
    snapshots: list[pd.Timestamp],
    output: list[float | None],
    power: tuple[float | None, str],
    energy: tuple[float | None, str],
) -> str | None:
    span = _span_note(snapshots)
    power_capacity, power_unit = power
    if form == "generator":
        values = [v for v in output if v is not None]
        if power_capacity is None or not values or span is None:
            return None
        share = format_number(sum(values) / len(values) / power_capacity * 100)
        capacity = format_quantity(power_capacity, power_unit)
        return f"{carrier} ran at {share}% of its {capacity} over {span[0]} days"
    parts: list[str] = []
    if power_capacity is not None:
        parts.append(f"{format_quantity(power_capacity, power_unit)} power")
    if energy[0] is not None:
        parts.append(f"{format_quantity(energy[0], energy[1])} energy")
    if span is not None:
        parts.append(f"{span[0]} days of {span[1]} dispatch")
    return ", ".join(parts) or None


def _table(
    form: Form,
    carrier: str,
    snapshots: list[pd.Timestamp],
    values: dict[str, list[float | None] | None],
    power: tuple[float | None, str],
    energy: tuple[float | None, str | None],
    layout: str | None,
) -> TableData:
    """The long-form table, its series specs and its capacity lines."""
    power_capacity, power_unit = power
    energy_capacity, energy_unit = energy
    discharge, charge, output, soc = (
        values["discharge"],
        values["charge"],
        values["output"],
        values["soc"],
    )
    columns = (
        {"Output": output or []}
        if form == "generator"
        else {
            DISCHARGE: discharge or [],
            CHARGE: charge or [],
            STATE_OF_CHARGE: soc or [None] * len(snapshots),
        }
    )
    stamps = [t.isoformat() for t in snapshots]
    rows: list[list[str | float | None]] = [
        [stamp, name, column[i]]
        for i, stamp in enumerate(stamps)
        for name, column in columns.items()
    ]
    specs = {
        name: SeriesSpec(axis="primary", unit=power_unit, carrier=carrier)
        for name in columns
        if name != STATE_OF_CHARGE
    }
    lines: list[ReferenceLine] = []
    first = next(iter(columns))
    if form == "generator":
        if power_capacity is not None:
            lines.append(
                ReferenceLine(
                    value=power_capacity,
                    label=f"capacity {format_quantity(power_capacity, power_unit)}",
                    series=first,
                )
            )
    else:
        specs[STATE_OF_CHARGE] = SeriesSpec(
            axis="secondary", unit=energy_unit, carrier=carrier
        )
        if power_capacity is not None:
            label = format_quantity(power_capacity, power_unit)
            lines.append(
                ReferenceLine(value=power_capacity, label=f"+{label}", series=first)
            )
            lines.append(
                ReferenceLine(
                    value=-power_capacity, label=f"\u2212{label}", series=first
                )
            )
        if energy_capacity is not None:
            lines.append(
                ReferenceLine(
                    value=energy_capacity,
                    axis="secondary",
                    label=format_quantity(energy_capacity, energy_unit),
                    series=STATE_OF_CHARGE,
                )
            )
    layout = "stacked" if form == "storage" and layout != "single" else "overlay"
    return TableData(
        columns=["snapshot", "series", "value"],
        rows=rows,
        encoding=Encoding(
            x="snapshot",
            series="series",
            time=True,
            layout=layout,
            series_specs=specs,
            reference_lines=lines,
        ),
    )


def _chart_payload(
    reader: RecordReader,
    records: Sequence[Path],
    query: DispatchQuery,
    form: Form,
) -> ChartPayload:
    _require_flat_solved(reader)
    candidates = _candidates(reader, form)
    if not candidates:
        msg = f"the network has no {form} carrier"
        raise UnprocessableError(msg)
    carrier = query.carrier
    notes: list[str] = []
    if carrier is None:
        carrier = _pick_carrier(records, candidates, form, query.window)
        verb = "supplies" if form == "generator" else "cycles"
        notes.append(
            f"carrier: {carrier}, the one of {len(candidates)} that {verb} "
            "the most; set carrier to draw another"
        )
    elif carrier not in candidates:
        shown = ", ".join(candidates[:MAX_CANDIDATES])
        if len(candidates) > MAX_CANDIDATES:
            shown += ", …"
        msg = f"carrier {carrier!r} is not a {form} carrier; candidates: {shown}"
        raise UnprocessableError(msg)

    snapshots, supply, withdrawal = _power(records, carrier, form, query.window)
    require_within_row_limit(len(snapshots) * (1 if form == "generator" else 3))
    if not (supply.fillna(0.0) != 0).any() and not (withdrawal.fillna(0.0) != 0).any():
        msg = f"carrier {carrier!r} never operates in the window"
        raise UnprocessableError(msg)

    if form == "generator":
        power_capacity, power_unit = _capacity_of(
            records, carrier, GENERATOR_COMPONENTS
        )
        energy_capacity, energy_unit = None, None
        soc = None
        discharge: list[float | None] = []
        charge: list[float | None] = []
        output = _clean(supply)
    else:
        power_capacity, power_unit = _capacity_of(records, carrier, ["StorageUnit"])
        energy_capacity, energy_unit = _capacity_of(
            records, carrier, STORAGE_COMPONENTS, storage=True
        )
        soc = _state_of_charge(reader, carrier, snapshots, query.window)
        discharge, charge, output = _clean(supply), _clean(withdrawal, negate=True), []
        if power_capacity is None:
            power_unit = None
    power_unit = power_unit or DEFAULT_POWER_UNIT
    energy_unit = (energy_unit or DEFAULT_ENERGY_UNIT) if form == "storage" else None
    readout = _readout(
        form,
        carrier,
        snapshots,
        output,
        (power_capacity, power_unit),
        (energy_capacity, energy_unit or DEFAULT_ENERGY_UNIT),
    )
    if readout:
        notes.append(readout)
    data = _table(
        form,
        carrier,
        snapshots,
        {"discharge": discharge, "charge": charge, "output": output, "soc": soc},
        (power_capacity, power_unit),
        (energy_capacity, energy_unit),
        query.layout,
    )
    return ChartPayload(
        data=data,
        unit=power_unit,
        notes=notes,
        carriers=carrier_styles(records, [carrier]),
    )


class DispatchSource:
    """One carrier's dispatch, read through `recordstats`."""

    name: Final = "dispatch"
    binds: Final = "records"

    def render(self, definition: DispatchChart, bound: Bound) -> ChartPayload:
        """Resolve the carrier and read its dispatch."""
        records = list(bound.locals.values())
        with open_record(records[0]) as reader:
            return _chart_payload(
                reader, records[:1], definition.query, definition.form
            )

    def title(self, definition: DispatchChart) -> str:
        """`"Battery dispatch"`: the carrier's name, else just `"Dispatch"`."""
        carrier = definition.query.carrier
        return default_title(definition, suffix="dispatch" if carrier else None)

    def lint(self, definition: DispatchChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return table_lint(payload)

    def check(self, definition: DispatchChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = DispatchSource()
