"""The map lens' time-varying metrics: energy balance per bus, flow per branch.

A thin adapter over the statistics engine (`compute_on_record`), like
`metrics`. `X` is the resolved bus carrier, `T(X)` its transmission carriers.
A bus's energy is the engine's `energy_balance` on `X` grouped by
`(bus, carrier)`, `T(X)` dropped and summed over component. A branch's flow is
the engine's `transmission` as a time mean, grouped by `(name, carrier)`. Both
are asked for the frame's step and window; the engine buckets by the first
snapshot of each step and `time` labels the steps, so the answers are laid out
on `time`'s own step metadata.

A step is one of `"all"`, `"M"`, `"W"`, `"D"`, `"snapshot"`, where `"all"` is
no step. A record whose snapshot axis is not a timestamp supports only `"all"`
and `"snapshot"`. A multi-period or stochastic record is refused (`support`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict, Unpack

import pandas as pd

from pypsa_app.backend.services.map.metrics import (
    BRANCH_TYPES,
    EngineOptions,
    UnknownBusCarrierError,
    branch_members,
    engine_frame,
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.support import (
    FLOW_OUTPUTS,
    require_flat_record,
)
from pypsa_app.backend.services.statistics.time import (
    MapFrameSteps,
    MapHorizon,
    Step,
    Window,
    bucketed_axis,
    steps_metadata,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL

__all__ = [
    "MapFrameBranches",
    "MapFrameBuses",
    "MapFrameSteps",
    "MapFrames",
    "MapHorizon",
    "Step",
    "UnknownBusCarrierError",
    "asked",
    "network_map_frames",
    "on_steps",
    "step_labels",
]

_DEFAULT_ENERGY_UNIT = "MWh"


class MapFrameBuses(TypedDict):
    bus: list[str]
    carrier: list[str]
    energy: list[list[float | None]]  # energy[k][j]: step k, row j


class MapFrameBranches(TypedDict):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    flow: list[list[float | None]]  # flow[k][i]: step k, row i


class MapFrames(TypedDict):
    carrier: str | None
    has_results: bool
    datetime: bool
    step: Step
    units: dict[str, str]
    horizon: MapHorizon | None
    transmission_carriers: list[str]
    steps: MapFrameSteps
    buses: MapFrameBuses
    branches: MapFrameBranches


def network_map_frames(
    record_path: Path,
    bus_carrier: str | None,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> MapFrames:
    """Time-varying energy balance and flow for one bus carrier of the record.

    `bus_carrier=None` resolves to AC when the record has AC buses, else the
    first carrier by name. Raises `UnknownBusCarrierError` when `bus_carrier`
    is given and no bus carries it.

    `step` defaults to `"all"` (the whole horizon, one bucket). A calendar or
    `"snapshot"` step on a non-timestamp axis is coerced to `"snapshot"`.
    `start`/`end` window the snapshots (inclusive/exclusive) and are ignored
    on a non-timestamp axis.

    Unsolved (`"p"` and `"p0"` both absent from outputs) reports `has_results`
    false with empty `steps`/`buses`/`branches`, `horizon` and `step` still
    filled. A record with no buses does the same, `horizon` filled whenever
    snapshots exist.
    """
    with record_sql(record_path) as sql:
        require_flat_record(sql)
        has_results = bool(sql.outputs & FLOW_OUTPUTS)
        is_datetime = sql.snapshot_is_timestamp
        horizon = time.horizon(time.axis(sql), is_datetime=is_datetime)
        effective_step = time.effective_step(step, is_datetime=is_datetime)

        resolved = resolve_carrier(sql, bus_carrier)
        if resolved is None:
            return _empty_frames(
                has_results=has_results,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
            )
        carriers = transmission_carriers(sql, resolved)
        window = Window(
            is_datetime=is_datetime, step=effective_step, start=start, end=end
        )
        if not has_results:
            return _empty_frames(
                carrier=resolved,
                has_results=False,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
                units={"energy_balance": _energy_unit(sql, resolved), "flow": "MW"},
                transmission_carriers=carriers,
            )

        steps_meta, labels = step_labels(sql, window)
        energy, unit = _bus_energy(sql, resolved, carriers, window, steps_meta, labels)
        flow = _branch_flow(sql, resolved, window, steps_meta, labels)
        return MapFrames(
            carrier=resolved,
            has_results=True,
            datetime=is_datetime,
            step=effective_step,
            units={"energy_balance": unit, "flow": "MW"},
            horizon=horizon,
            transmission_carriers=carriers,
            steps=steps_meta,
            buses=energy,
            branches=flow,
        )


def _empty_frames(
    *,
    has_results: bool,
    is_datetime: bool,
    step: Step,
    horizon: MapHorizon | None,
    carrier: str | None = None,
    units: dict[str, str] | None = None,
    transmission_carriers: list[str] | None = None,
) -> MapFrames:
    return MapFrames(
        carrier=carrier,
        has_results=has_results,
        datetime=is_datetime,
        step=step,
        units=units or {"energy_balance": _DEFAULT_ENERGY_UNIT, "flow": "MW"},
        horizon=horizon,
        transmission_carriers=transmission_carriers or [],
        steps=MapFrameSteps(start=[], weight=[]),
        buses=MapFrameBuses(bus=[], carrier=[], energy=[]),
        branches=MapFrameBranches(name=[], component=[], carrier=[], flow=[]),
    )


def _energy_unit(sql: RecordSQL, resolved: str) -> str:
    _frame, unit = engine_frame(
        sql, "energy_balance", bus_carrier=resolved, groupby=["bus", "carrier"]
    )
    return unit or _DEFAULT_ENERGY_UNIT


def step_labels(
    sql: RecordSQL, window: Window
) -> tuple[MapFrameSteps, dict[object, str]]:
    """The step metadata and the label of each bucket the engine returns.

    The engine labels a bucket by its first snapshot, `time` by the bucket's
    start (the truncated month, the snapshot itself), so the first snapshot of
    each bucket maps to `time`'s label. Step `"all"` has no bucket column.
    """
    bucketed = bucketed_axis(sql, window)
    steps_meta, by_start = steps_metadata(bucketed, window)
    if window.step == "all":
        return steps_meta, {}
    first = bucketed.groupby("step_start")["snapshot"].min()
    return steps_meta, {
        label_key(snapshot): by_start[start] for start, snapshot in first.items()
    }


def label_key(value: object) -> object:
    return pd.Timestamp(value) if not isinstance(value, int | float) else int(value)


def asked(
    sql: RecordSQL, metric: str, window: Window, **options: Unpack[EngineOptions]
) -> tuple[pd.DataFrame, str | None]:
    """`engine_frame` for `window`'s step and snapshot bounds (`"all"` is no step)."""
    options["step"] = None if window.step == "all" else window.step
    options["start"] = window.start
    options["end"] = window.end
    return engine_frame(sql, metric, **options)


def on_steps(
    frame: pd.DataFrame,
    keys: list[str],
    index: pd.Index,
    steps_meta: MapFrameSteps,
    labels: dict[object, str],
) -> pd.DataFrame:
    """`frame` as one row per `index` entry, one column per step label, 0 elsewhere."""
    steps = steps_meta["start"]
    if "step" in frame.columns:
        frame = frame.assign(step=[labels.get(label_key(v)) for v in frame["step"]])
        frame = frame.dropna(subset=["step"])
    else:
        frame = frame.assign(step=steps[0] if steps else None)
    pivot = frame.pivot_table(index=keys, columns="step", values="value", aggfunc="sum")
    return pivot.reindex(index=index, columns=steps, fill_value=0.0).fillna(0.0)


def _bus_energy(
    sql: RecordSQL,
    resolved: str,
    carriers: list[str],
    window: Window,
    steps_meta: MapFrameSteps,
    labels: dict[object, str],
) -> tuple[MapFrameBuses, str]:
    """Per-`(bus, carrier)` energy, one column per step, all-zero rows dropped."""
    frame, unit = asked(
        sql, "energy_balance", window, bus_carrier=resolved, groupby=["bus", "carrier"]
    )
    unit = unit or _DEFAULT_ENERGY_UNIT
    frame = frame[~frame["carrier"].isin(carriers)]
    if frame.empty or not steps_meta["start"]:
        return MapFrameBuses(bus=[], carrier=[], energy=[]), unit
    keys = ["bus", "carrier"]
    index = pd.MultiIndex.from_frame(
        frame[keys].drop_duplicates().sort_values(keys), names=keys
    )
    pivot = on_steps(frame, keys, index, steps_meta, labels)
    kept = pivot[(pivot != 0.0).any(axis=1)]
    # `energy[k][j]`: outer index is the step, so transpose the row-major table.
    return MapFrameBuses(
        bus=[bus for bus, _ in kept.index],
        carrier=[carrier for _, carrier in kept.index],
        energy=[[clean_float(v) for v in column] for column in kept.to_numpy().T],
    ), unit


def _branch_flow(
    sql: RecordSQL,
    resolved: str,
    window: Window,
    steps_meta: MapFrameSteps,
    labels: dict[object, str],
) -> MapFrameBranches:
    """Per-branch flow (the mean first-port flow over each step)."""
    members = branch_members(sql, resolved)
    frame, _unit = asked(
        sql,
        "transmission",
        window,
        bus_carrier=resolved,
        groupby=["name", "carrier"],
        components=BRANCH_TYPES,
        groupby_time="mean",
        drop_zero=False,
    )
    keys = ["component", "name", "carrier"]
    frame = frame.merge(members, on=["component", "name"], how="inner")
    if frame.empty or not steps_meta["start"]:
        return MapFrameBranches(name=[], component=[], carrier=[], flow=[])
    index = pd.MultiIndex.from_frame(
        frame[keys].drop_duplicates().sort_values(["component", "name"]),
        names=keys,
    )
    pivot = on_steps(frame, keys, index, steps_meta, labels)
    return MapFrameBranches(
        name=[name for _, name, _ in pivot.index],
        component=[component for component, _, _ in pivot.index],
        carrier=[
            None if not carrier or pd.isna(carrier) else str(carrier)
            for _, _, carrier in pivot.index
        ],
        flow=[[clean_float(v) for v in column] for column in pivot.to_numpy().T],
    )
