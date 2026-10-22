"""The `dispatch` source: one carrier's operation over time, zoomable.

`storage` draws a storage carrier's discharging above zero and charging below
it, with its state of charge on a second panel sharing the time axis;
`generator` draws one generator carrier's output against its capacity. The
carrier is the query's, or the one that supplied the most energy when the
query names none. Everything is sent at the record's own resolution; the
client samples it per pixel (`compilers/dispatch.py`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, Literal, cast

import pandas as pd

from pypsa_app.backend.schemas.charts import ChartSpec, DispatchQuery, Encoding
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.dispatch import (
    DispatchPanel,
    DispatchSeries,
    dispatch_panels,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key, label
from pypsa_app.backend.services.charts.profile import (
    RecordProfile,
    record_profile,
    refuse_undrawable,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.time import Window, window_conditions
from recordstats.views import record_sql
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from recordstats.vocabulary import SnapshotWindow

STORAGE: Final = ("Store", "StorageUnit")
GENERATOR: Final = ("Generator",)
# A snapshot's supply is a power, whatever the engine labels a per-snapshot row.
POWER_UNIT: Final = "MW"
# How many candidate carriers a refusal lists.
_LISTED: Final = 12
# The state of charge of each storage component, and its output attribute.
_CHARGE_OUTPUTS: Final = (("StorageUnit", "state_of_charge"), ("Store", "e"))


def energy_storage_carriers(profile: RecordProfile) -> list[str]:
    """The storage carriers on energy buses: a CO2 store holds tonnes, not a
    dispatch."""
    mass = {c for b in profile.bus_carriers if b.mass for c in b.carriers}
    return [c for c in profile.storage_carriers if c not in mass]


class DispatchSource:
    """One carrier's operation over time: storage with its state of charge,
    or a generator against its capacity."""

    name: Final = "dispatch"
    description = (
        "One carrier's operation over a zoomable time axis, one network. "
        "storage: discharging up, charging down, the state of charge on a "
        "second panel; generator: the output against its capacity. Leave "
        "carrier unset for the one that supplied the most energy."
    )
    query_model = DispatchQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Read the carrier's series and capacities and compile the panels."""
        params = cast("DispatchQuery", query)  # parse_definition validated it
        (record,) = records
        (network_id,) = network_ids
        profile = record_profile(record)
        refuse_undrawable(
            profile, params.period, what="dispatch is read off the optimised operation"
        )
        if profile.snapshot_start is None:
            msg = "the snapshots are not timestamps; dispatch draws a time axis"
            raise ChartRenderError(msg)
        if profile.stochastic:
            msg = "the network is stochastic; dispatch draws one scenario, not yet"
            raise ChartRenderError(msg)
        storage = form == "storage"
        components = STORAGE if storage else GENERATOR
        candidates = (
            energy_storage_carriers(profile)
            if storage
            else list(profile.generator_carriers)
        )
        if not candidates:
            msg = f"no {'storage' if storage else 'generator'} carrier to draw"
            raise ChartRenderError(msg)
        notes: list[str] = []
        carrier = _pick(params.carrier, candidates, components, record, network_id)
        if params.carrier is None:
            notes.append(
                f"carrier: {carrier}, the one of {len(candidates)} that "
                f"{'cycles' if storage else 'supplies'} the most; set carrier to draw "
                "another"
            )
        period = _period(profile, params.period, notes)

        supply = _series(
            "supply", carrier, components, params.window, record, network_id, period
        )
        panels: list[DispatchPanel] = []
        tidy: list[tuple[str, str, float]] = []
        if storage:
            withdrawal = _series(
                "withdrawal",
                carrier,
                components,
                params.window,
                record,
                network_id,
                period,
            )
            withdrawal["value"] = -withdrawal["value"]
            if _all_zero(supply) and _all_zero(withdrawal):
                raise ChartRenderError(_idle(carrier, params.window))
            discharge = _measurement(f"{carrier} discharge", carrier, supply, tidy)
            charge = _measurement(f"{carrier} charge", carrier, withdrawal, tidy)
            power_cap, _ = _capacity(
                carrier, ("StorageUnit",), record, network_id, period
            )
            energy_cap, energy_unit = _capacity(
                carrier, components, record, network_id, period, storage=True
            )
            charge_state = _state_of_charge(record, carrier, params.window, period)
            soc = _measurement(
                f"{carrier} state of charge", carrier, charge_state, tidy
            )
            panels.append(
                DispatchPanel(POWER_UNIT, [discharge, charge], power_cap, mirrored=True)
            )
            panels.append(DispatchPanel(energy_unit, [soc], energy_cap))
        else:
            if _all_zero(supply):
                raise ChartRenderError(_idle(carrier, params.window))
            output = _measurement(carrier, carrier, supply, tidy)
            cap, _ = _capacity(carrier, components, record, network_id, period)
            panels.append(DispatchPanel(POWER_UNIT, [output], cap))
        drawn = dispatch_panels(panels)
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=POWER_UNIT,
            carriers=carrier_styles(records, {carrier}),
            notes=notes,
            encoding=Encoding(x="snapshot", series="series", time=True),
            data=chart_data(
                pd.DataFrame(tidy, columns=["snapshot", "series", "value"])
            ),
        )


SOURCE = DispatchSource()


def _pick(
    wanted: str | None,
    candidates: list[str],
    components: tuple[str, ...],
    record: Path,
    network_id: str,
) -> str:
    """`wanted` when it is a candidate, else the candidate that supplied the
    most energy over the horizon."""
    if wanted is not None:
        if wanted in candidates:
            return wanted
        listed = ", ".join(candidates[:_LISTED])
        more = (
            f" and {len(candidates) - _LISTED} more"
            if len(candidates) > _LISTED
            else ""
        )
        kind = components[-1].lower()
        msg = f"carrier {wanted!r} is not a {kind} carrier; try {listed}{more}"
        raise ChartRenderError(msg)
    totals = _totals("supply", candidates, components, record, network_id)
    if components == STORAGE:
        # what cycles: a store that only ever fills or only ever drains (a
        # product or fuel stock) ranks by the smaller of its two directions
        drained = _totals("withdrawal", candidates, components, record, network_id)
        totals = {c: min(totals.get(c, 0.0), drained.get(c, 0.0)) for c in candidates}
    if not totals or max(totals.values()) <= 0:
        return candidates[0]
    return max(candidates, key=lambda c: totals.get(c, 0.0))


def _totals(
    metric: Literal["supply", "withdrawal"],
    candidates: list[str],
    components: tuple[str, ...],
    record: Path,
    network_id: str,
) -> dict[str, float]:
    """`metric` summed over the horizon per candidate carrier."""
    profile = record_profile(record)
    keys = ("period", "carrier") if profile.multi_period else ("carrier",)
    frame, _ = pair_frame(
        metric,
        keys,
        [record],
        [network_id],
        time_sum=True,
        components=components,
        allow_empty=True,
    )
    frame = frame[frame["carrier"].isin(candidates)]
    totals = frame.groupby("carrier", sort=False)["value"].sum()
    return {
        str(c): float(v) for c, v in zip(totals.index, totals.to_numpy(), strict=True)
    }


def _period(profile: RecordProfile, wanted: int | None, notes: list[str]) -> int | None:
    """The period drawn: the query's, else the last one of a multi-period record."""
    if not profile.multi_period:
        return None
    if wanted is not None:
        return wanted
    last = profile.periods[-1]
    count = len(profile.periods)
    notes.append(f"period: {last}, the last of {count}; set period to draw another")
    return last


def _series(
    metric: Literal["supply", "withdrawal"],
    carrier: str,
    components: tuple[str, ...],
    window: SnapshotWindow | None,
    record: Path,
    network_id: str,
    period: int | None,
) -> pd.DataFrame:
    """`[snapshot, value]` of `metric` summed over the carrier's members."""
    query = StatisticsQuery(
        metric=metric,
        networks=[network_id],
        groupby=["carrier"],
        groupby_time="none",
        window=window,
        # every snapshot, idle ones included: the axis and the sampling need them
        drop_zero=False,
        filters=StatisticsFilters(carrier=carrier, components=list(components)),
    )
    result = compute_statistics(query, [record])
    frame = result.frame
    if len(frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(frame), MAX_ROWS)
    frame = _in_period(frame, period)
    if frame.empty or "snapshot" not in frame.columns:
        return pd.DataFrame({"snapshot": [], "value": []})
    return frame.groupby("snapshot", sort=True, as_index=False)["value"].sum()


def _in_period(frame: pd.DataFrame, period: int | None) -> pd.DataFrame:
    if period is None or "period" not in frame.columns:
        return frame
    return frame[frame["period"] == period]


def _capacity(
    carrier: str,
    components: tuple[str, ...],
    record: Path,
    network_id: str,
    period: int | None,
    *,
    storage: bool = False,
) -> tuple[float | None, str | None]:
    """The carrier's optimal capacity over `components` (energy with
    `storage`), None when none of them carries it."""
    query = StatisticsQuery(
        metric="optimal_capacity",
        networks=[network_id],
        groupby=["carrier"],
        storage=storage,
        filters=StatisticsFilters(carrier=carrier, components=list(components)),
    )
    result = compute_statistics(query, [record])
    frame = _in_period(result.frame, period)
    total = float(frame["value"].sum()) if not frame.empty else 0.0
    return (total if total > 0 else None), result.unit


def _state_of_charge(
    record: Path, carrier: str, window: SnapshotWindow | None, period: int | None
) -> pd.DataFrame:
    """`[snapshot, value]`: the carrier's stored energy, every member summed."""
    with record_sql(record) as sql:
        parts = [
            f"SELECT o.period, o.snapshot, o.value FROM {sql.output(attribute)} o "  # noqa: S608 our own view names
            f"JOIN {sql.static(component)} s ON s.name = o.name "
            "WHERE s.carrier = $carrier AND o.snapshot IS NOT NULL"
            for component, attribute in _CHARGE_OUTPUTS
            if component in sql.components
        ]
        if not parts:
            return pd.DataFrame({"snapshot": [], "value": []})
        where, params = window_conditions(
            "snapshot",
            Window(
                is_datetime=sql.snapshot_is_timestamp,
                step="snapshot",
                start=window.start if window else None,
                end=window.end if window else None,
            ),
        )
        frame = sql.query(
            "SELECT period, snapshot, SUM(value) AS value "  # noqa: S608 our own view names
            f"FROM ({' UNION ALL '.join(parts)}) AS stored {where} "
            "GROUP BY period, snapshot ORDER BY snapshot",
            {"carrier": carrier, **params},
        )
    if period is not None and "period" in frame.columns:
        frame = frame[frame["period"] == period]
    return frame[["snapshot", "value"]]


def _measurement(
    name: str, carrier: str, frame: pd.DataFrame, tidy: list[tuple[str, str, float]]
) -> DispatchSeries:
    points: list[list[Any]] = []
    for snapshot, value in zip(frame["snapshot"], frame["value"], strict=True):
        if pd.isna(value):
            continue
        stamp, amount = label(pd.Timestamp(snapshot)), round(float(value), 6)
        points.append([stamp, amount])
        tidy.append((stamp, name, amount))
    return DispatchSeries(name, color_key("carrier", carrier), points)


def _all_zero(frame: pd.DataFrame) -> bool:
    return frame.empty or bool((frame["value"].fillna(0.0) == 0.0).all())


def _idle(carrier: str, window: SnapshotWindow | None) -> str:
    where = " in the window" if window is not None else ""
    return f"{carrier} never operates{where}; nothing to draw"
