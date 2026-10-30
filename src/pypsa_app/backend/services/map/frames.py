"""The map lens' time-varying metrics, energy balance per bus and flow per branch.

A thin adapter over the statistics engine (`RecordReader.statistics`), like
`metrics`. `X` is the resolved bus carrier, `T(X)` its transmission carriers.
A bus's energy is `energy_balance` on `X` grouped by `(bus, carrier)`, `T(X)`
dropped and summed over component. A branch's flow is `transmission` as a time
mean, grouped by `(name, carrier)`. Both are laid out on the reader's step axis,
since the engine buckets by the first snapshot of each step.

A step is one of `"all"` (no step), `"M"`, `"W"`, `"D"` or `"snapshot"`. A
record whose snapshot axis is not a timestamp supports only `"all"` and
`"snapshot"`. A multi-period or stochastic record is refused (`FlatRecordRequired`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict, Unpack

import pandas as pd

from pypsa_app.backend.schemas.network import (
    MapFramesResponse,
    MapFrameSteps,
    MapHorizon,
)
from pypsa_app.backend.services.map.metrics import (
    BRANCH_TYPES,
    EngineOptions,
    branch_members,
    bus_energy_unit,
    engine_frame,
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import open_record

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader, Step, StepAxis

__all__ = ["MapFrameBranches", "MapFrameBuses", "network_map_frames"]

_DEFAULT_ENERGY_UNIT = "MWh"


@dataclass(frozen=True)
class _Request:
    """The step axis asked for, its engine-bucket labels and the window bounds."""

    stepped: StepAxis
    labels: dict[object, str]
    start: datetime | None
    end: datetime | None


# `p` (one-port members) or `p0` (branch ports) marks dispatch, narrower than
# `RecordReader.has_results`, which also counts the optimized nominal values.
FLOW_OUTPUTS = frozenset({"p", "p0"})


class MapFrameBuses(TypedDict):
    bus: list[str]
    carrier: list[str]
    energy: list[list[float | None]]  # energy[k][j]: step k, row j


class MapFrameBranches(TypedDict):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    flow: list[list[float | None]]  # flow[k][i]: step k, row i


def network_map_frames(
    record_path: Path,
    bus_carrier: str | None,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> MapFramesResponse:
    """Time-varying energy balance and flow for one bus carrier of the record.

    `bus_carrier=None` resolves to AC when the record has AC buses, else the
    first carrier by name. Raises `NotFoundError` when `bus_carrier`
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
    with open_record(record_path) as reader:
        reader.require_flat()
        has_results = bool(reader.outputs & FLOW_OUTPUTS)
        is_datetime = reader.snapshot_is_timestamp
        found = reader.horizon()
        horizon = None if found is None else MapHorizon(**found)
        stepped = reader.steps(step, start, end)
        effective_step = stepped.step

        resolved = resolve_carrier(reader, bus_carrier)
        if resolved is None:
            return _empty_frames(
                has_results=has_results,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
            )
        carriers = transmission_carriers(reader, resolved)
        if not has_results:
            return _empty_frames(
                carrier=resolved,
                has_results=False,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
                units={
                    "energy_balance": bus_energy_unit(
                        reader, resolved, _DEFAULT_ENERGY_UNIT
                    ),
                    "flow": "MW",
                },
                transmission_carriers=carriers,
            )

        request = _Request(stepped, _step_labels(stepped), start, end)
        energy, unit = _bus_energy(reader, resolved, carriers, request)
        flow = _branch_flow(reader, resolved, request)
        return MapFramesResponse(
            carrier=resolved,
            has_results=True,
            datetime=is_datetime,
            step=effective_step,
            units={"energy_balance": unit, "flow": "MW"},
            horizon=horizon,
            transmission_carriers=carriers,
            steps=MapFrameSteps(start=stepped.start, weight=stepped.weight),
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
) -> MapFramesResponse:
    return MapFramesResponse(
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


def _step_labels(stepped: StepAxis) -> dict[object, str]:
    """The label of each engine bucket, keyed by its first snapshot."""
    if stepped.step == "all":
        return {}
    return {
        _label_key(first): label
        for first, label in zip(stepped.first, stepped.start, strict=True)
    }


def _label_key(value: object) -> object:
    return pd.Timestamp(value) if not isinstance(value, int | float) else int(value)


def _asked(
    reader: RecordReader,
    metric: str,
    request: _Request,
    **options: Unpack[EngineOptions],
) -> tuple[pd.DataFrame, str | None]:
    """`engine_frame` for the step and bounds asked for (`"all"` is no step)."""
    step = request.stepped.step
    options["step"] = None if step == "all" else step
    options["start"] = request.start
    options["end"] = request.end
    return engine_frame(reader, metric, **options)


def _on_steps(
    frame: pd.DataFrame,
    keys: list[str],
    index: pd.Index,
    stepped: StepAxis,
    labels: dict[object, str],
) -> pd.DataFrame:
    """`frame` as one row per `index` entry, one column per step label, 0 elsewhere."""
    steps = stepped.start
    if "step" in frame.columns:
        frame = frame.assign(step=[labels.get(_label_key(v)) for v in frame["step"]])
        frame = frame.dropna(subset=["step"])
    else:
        frame = frame.assign(step=steps[0] if steps else None)
    pivot = frame.pivot_table(index=keys, columns="step", values="value", aggfunc="sum")
    return pivot.reindex(index=index, columns=steps, fill_value=0.0).fillna(0.0)


def _bus_energy(
    reader: RecordReader,
    resolved: str,
    carriers: list[str],
    request: _Request,
) -> tuple[MapFrameBuses, str]:
    """Per-`(bus, carrier)` energy, one column per step, all-zero rows dropped."""
    stepped = request.stepped
    frame, _unit = _asked(
        reader,
        "energy_balance",
        request,
        bus_carrier=resolved,
        groupby=["bus", "carrier"],
    )
    unit = bus_energy_unit(reader, resolved, _DEFAULT_ENERGY_UNIT)
    frame = frame[~frame["carrier"].isin(carriers)]
    if frame.empty or not stepped.start:
        return MapFrameBuses(bus=[], carrier=[], energy=[]), unit
    keys = ["bus", "carrier"]
    index = pd.MultiIndex.from_frame(
        frame[keys].drop_duplicates().sort_values(keys), names=keys
    )
    pivot = _on_steps(frame, keys, index, stepped, request.labels)
    kept = pivot[(pivot != 0.0).any(axis=1)]
    return MapFrameBuses(
        bus=[bus for bus, _ in kept.index],
        carrier=[carrier for _, carrier in kept.index],
        energy=[[clean_float(v) for v in column] for column in kept.to_numpy().T],
    ), unit


def _branch_flow(
    reader: RecordReader,
    resolved: str,
    request: _Request,
) -> MapFrameBranches:
    """Per-branch flow (the mean first-port flow over each step)."""
    stepped = request.stepped
    members = branch_members(reader, resolved)
    frame, _unit = _asked(
        reader,
        "transmission",
        request,
        bus_carrier=resolved,
        groupby=["name", "carrier"],
        components=BRANCH_TYPES,
        groupby_time="mean",
        drop_zero=False,
    )
    keys = ["component", "name", "carrier"]
    frame = frame.merge(members, on=["component", "name"], how="inner")
    if frame.empty or not stepped.start:
        return MapFrameBranches(name=[], component=[], carrier=[], flow=[])
    index = pd.MultiIndex.from_frame(
        frame[keys].drop_duplicates().sort_values(["component", "name"]),
        names=keys,
    )
    pivot = _on_steps(frame, keys, index, stepped, request.labels)
    return MapFrameBranches(
        name=[name for _, name, _ in pivot.index],
        component=[component for component, _, _ in pivot.index],
        carrier=[
            None if not carrier or pd.isna(carrier) else str(carrier)
            for _, _, carrier in pivot.index
        ],
        flow=[[clean_float(v) for v in column] for column in pivot.to_numpy().T],
    )
