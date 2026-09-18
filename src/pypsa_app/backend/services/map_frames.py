"""The map lens' time-varying metrics: energy balance per bus, flow per branch.

Pure pandas over `services.record.record_sql`, mirroring `map_metrics`'s
port-table pattern and reusing its `branch_ports`/`member_port_counts` so the
transmission branch set stays one definition. Never builds a `pypsa.Network`.

Vocabulary, matching the parity contract this module is built against (see
`.docs/map-time/shared.md`). `X` is the resolved bus carrier, `T(X)` its
transmission carriers. Per snapshot, a one-port member contributes at its
attached `X` bus with its own `sign` column, reading the `p` output; a branch
member contributes at each of its ports on an `X` bus with sign -1, reading
`p{k}`, `k` being that port's 0-based position by connection `order_key`.
Members whose own carrier is in `T(X)` are excluded from the bus side.

A step is one of `"snapshot"`, `"h"`, `"D"`, `"W"`. Its `energy` is the sum of
the bus-side value over its snapshots (MWh under unit snapshot weights, the
pinned datarecord writing none - see
https://github.com/lkslab/pypsa-app/issues/234). Its `flow` is the mean of
`p0` over its snapshots. A record whose snapshot axis is not a timestamp
supports only `"snapshot"`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict

import pandas as pd

from pypsa_app.backend.services.map_geo import (
    UnknownBusCarrierError,
    resolve_bus_carrier,
)
from pypsa_app.backend.services.map_metrics import (
    ONE_PORT_COMPONENTS,
    branch_ports,
    member_port_counts,
)
from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.services.record import RecordSQL

__all__ = [
    "STEP_HOURS",
    "MapFrameBranches",
    "MapFrameBuses",
    "MapFrameSteps",
    "MapFrames",
    "MapHorizon",
    "Step",
    "UnknownBusCarrierError",
    "network_map_frames",
    "pick_step",
]

Step = Literal["snapshot", "h", "D", "W"]

STEP_HOURS: dict[Step, float] = {"snapshot": 1.0, "h": 1.0, "D": 24.0, "W": 168.0}

# DuckDB `date_trunc` unit per timestamp step. `snapshot` truncates to nothing.
_TRUNC_UNIT: dict[Step, str] = {"h": "hour", "D": "day", "W": "week"}

_HOUR_THRESHOLD = 72.0
_DAY_THRESHOLD = 24.0 * 90.0

# A record holding either output means it was solved: `p` for one-port
# members, `p0` for branch ports.
_RESULT_OUTPUTS = frozenset({"p", "p0"})

# `map_metrics.ONE_PORT_COMPONENTS` omits Load (it has no nominal-capacity
# attribute); energy balance needs it, with its own `sign` of -1.
_ONE_PORT_COMPONENTS = (*ONE_PORT_COMPONENTS, "Load")

# `end - start`, for a single-snapshot horizon, has no real spacing to read.
_FALLBACK_SPACING_HOURS = 1.0


def pick_step(span_hours: float, *, is_datetime: bool) -> Step:
    """The default step for a horizon spanning `span_hours`.

    Always `"snapshot"` off a non-timestamp axis. Otherwise hourly up to 72h,
    daily up to 90 days, weekly beyond.
    """
    if not is_datetime:
        return "snapshot"
    if span_hours <= _HOUR_THRESHOLD:
        return "h"
    if span_hours <= _DAY_THRESHOLD:
        return "D"
    return "W"


class MapHorizon(TypedDict):
    start: str
    end: str
    count: int


class MapFrameSteps(TypedDict):
    start: list[str]
    weight: list[float]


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

    `step` defaults to `pick_step` of the whole horizon; a timestamp step on a
    non-timestamp axis is coerced to `"snapshot"`. `start`/`end` window the
    snapshots (inclusive/exclusive) and are ignored on a non-timestamp axis.

    Unsolved (`"p"` and `"p0"` both absent from outputs) reports `has_results`
    false with empty `steps`/`buses`/`branches`, `horizon` and `step` still
    filled. A record with no buses does the same, `horizon` filled whenever
    snapshots exist.
    """
    with record_sql(record_path) as sql:
        has_results = bool(sql.outputs & _RESULT_OUTPUTS)
        is_datetime = sql.snapshot_is_timestamp
        axis = _axis(sql)
        horizon, span_hours = _horizon(axis, is_datetime=is_datetime)
        effective_step = _effective_step(
            step, is_datetime=is_datetime, span_hours=span_hours
        )

        if "Bus" not in sql.components:
            return _empty_frames(
                has_results=has_results,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
            )

        # The view name is our own `static_Bus`, never request input.
        buses = sql.query(f"SELECT name, carrier, unit FROM {sql.static('Bus')}")  # noqa: S608
        names = sorted(buses["carrier"].dropna().unique())
        if not names:
            return _empty_frames(
                has_results=has_results,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
            )
        resolved = resolve_bus_carrier(names, bus_carrier)
        carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
        units = {"energy_balance": _energy_unit(buses, resolved), "flow": "MW"}

        ports = branch_ports(sql, carrier_of_bus, nyears=1.0)
        member_ports = member_port_counts(ports, resolved)
        transmitting = member_ports.loc[member_ports["x_ports"] > 1, "own_carrier"]
        transmission_carriers = sorted(transmitting.dropna().unique())

        if not has_results:
            return _empty_frames(
                carrier=resolved,
                has_results=False,
                is_datetime=is_datetime,
                step=effective_step,
                horizon=horizon,
                units=units,
                transmission_carriers=transmission_carriers,
            )

        bucketed = _bucketed_axis(
            sql, is_datetime=is_datetime, step=effective_step, start=start, end=end
        )
        steps_meta, snapshot_to_label = _steps(bucketed, is_datetime=is_datetime)

        contributions = _contributions(
            sql, carrier_of_bus, resolved, transmission_carriers, ports
        )
        buses_frame = _bus_energy(sql, contributions, steps_meta, snapshot_to_label)
        branches_frame = _branch_flow(sql, member_ports, steps_meta, snapshot_to_label)

        return MapFrames(
            carrier=resolved,
            has_results=True,
            datetime=is_datetime,
            step=effective_step,
            units=units,
            horizon=horizon,
            transmission_carriers=transmission_carriers,
            steps=steps_meta,
            buses=buses_frame,
            branches=branches_frame,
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
        units=units or {"energy_balance": "MWh", "flow": "MW"},
        horizon=horizon,
        transmission_carriers=transmission_carriers or [],
        steps=MapFrameSteps(start=[], weight=[]),
        buses=MapFrameBuses(bus=[], carrier=[], energy=[]),
        branches=MapFrameBranches(name=[], component=[], carrier=[], flow=[]),
    )


def _axis(sql: RecordSQL) -> pd.DataFrame:
    """The whole snapshot axis, one `snapshot` column, ordered ascending."""
    view = sql.snapshot_axis
    return sql.query(f"SELECT snapshot FROM {view} ORDER BY snapshot")  # noqa: S608


def _horizon(
    axis: pd.DataFrame, *, is_datetime: bool
) -> tuple[MapHorizon | None, float]:
    """The whole axis' horizon and its span in hours (0 for a non-timestamp axis)."""
    if axis.empty:
        return None, 0.0
    count = len(axis)
    if not is_datetime:
        return MapHorizon(start="0", end=str(count), count=count), 0.0
    snapshots = pd.to_datetime(axis["snapshot"])
    axis_start = snapshots.iloc[0]
    if count > 1:
        spacing = snapshots.diff().dropna().median()
    else:
        spacing = pd.Timedelta(hours=_FALLBACK_SPACING_HOURS)
    axis_end = snapshots.iloc[-1] + spacing
    span_hours = (axis_end - axis_start).total_seconds() / 3600.0
    horizon = MapHorizon(
        start=axis_start.isoformat(), end=axis_end.isoformat(), count=count
    )
    return horizon, span_hours


def _effective_step(step: Step | None, *, is_datetime: bool, span_hours: float) -> Step:
    if not is_datetime:
        return "snapshot"
    if step is not None:
        return step
    return pick_step(span_hours, is_datetime=True)


def _energy_unit(buses: pd.DataFrame, resolved: str) -> str:
    """The single distinct non-empty `unit` of the `X` buses, else `"MWh"`."""
    on_x = buses.loc[buses["carrier"] == resolved, "unit"]
    units = sorted({value for value in on_x if isinstance(value, str) and value})
    return units[0] if len(units) == 1 else "MWh"


def _bucketed_axis(
    sql: RecordSQL,
    *,
    is_datetime: bool,
    step: Step,
    start: datetime | None,
    end: datetime | None,
) -> pd.DataFrame:
    """`(snapshot, position, step_start)`, window-filtered on a timestamp axis.

    `position` is the 0-based rank in the whole (unfiltered) axis, meaningful
    only off a non-timestamp axis, where the window is never applied.
    """
    view = sql.snapshot_axis
    where = ""
    params: dict[str, object] = {}
    if is_datetime:
        conditions = []
        if start is not None:
            conditions.append("snapshot >= $start")
            params["start"] = start
        if end is not None:
            conditions.append("snapshot < $end")
            params["end"] = end
        if conditions:
            where = f"WHERE {' AND '.join(conditions)}"
    step_expr = (
        f"date_trunc('{_TRUNC_UNIT[step]}', snapshot)"
        if is_datetime and step in _TRUNC_UNIT
        else "snapshot"
    )
    query = (
        "SELECT snapshot, row_number() OVER (ORDER BY snapshot) - 1 AS position, "  # noqa: S608
        f"{step_expr} AS step_start FROM {view} {where} ORDER BY snapshot"
    )
    return sql.query(query, params)


def _steps(
    bucketed: pd.DataFrame, *, is_datetime: bool
) -> tuple[MapFrameSteps, dict[object, str]]:
    """Step metadata plus a `snapshot -> step label` mapping, steps ascending."""
    if bucketed.empty:
        return MapFrameSteps(start=[], weight=[]), {}

    if is_datetime:
        label_of = {
            value: pd.Timestamp(value).isoformat()
            for value in bucketed["step_start"].unique()
        }
        working = bucketed.assign(_label=bucketed["step_start"].map(label_of))
    else:
        working = bucketed.assign(_label=bucketed["position"].astype(str))

    order = (
        working[["step_start", "_label"]].drop_duplicates().sort_values("step_start")
    )
    weight_by_label = working.groupby("_label").size()
    labels = list(order["_label"])
    steps_meta = MapFrameSteps(
        start=labels, weight=[float(weight_by_label[label]) for label in labels]
    )
    snapshot_to_label = dict(zip(working["snapshot"], working["_label"], strict=True))
    return steps_meta, snapshot_to_label


def _one_port_rows(
    sql: RecordSQL, carrier_of_bus: dict[str, str], resolved: str
) -> pd.DataFrame:
    """`(bus, carrier, sign, output_view, name)` rows, one per active `X`-bus port.

    Every one-port member reads the `p` output; `output_view` is carried as a
    column so the caller can group contributions by which output view to join.
    """
    frames = []
    for component in _ONE_PORT_COMPONENTS:
        if component not in sql.connections or component not in sql.components:
            continue
        conn_view = sql.connections_of(component)
        conn_query = f"SELECT name, bus FROM {conn_view} WHERE role = 'attached'"  # noqa: S608
        conns = sql.query(conn_query)
        if conns.empty:
            continue
        static_view = sql.static(component)
        statics = sql.query(
            f"SELECT name, carrier, active, sign FROM {static_view}"  # noqa: S608
        )
        merged = conns.merge(statics, on="name", how="left")
        merged["active"] = merged["active"].fillna(value=True)
        merged = merged[merged["bus"].map(carrier_of_bus) == resolved]
        merged = merged[merged["active"].astype(bool)]
        merged["output_view"] = "p"
        frames.append(merged[["bus", "carrier", "sign", "output_view", "name"]])
    if not frames:
        return pd.DataFrame(columns=["bus", "carrier", "sign", "output_view", "name"])
    return pd.concat(frames, ignore_index=True)


def _branch_rows(ports: pd.DataFrame, resolved: str) -> pd.DataFrame:
    """`(bus, carrier, sign, output_view, name)` rows, one per active port on X.

    `sign` is always -1 and `output_view` is `p{port}`, the port's 0-based
    position by connection `order_key`.
    """
    on_x = ports[(ports["bus_carrier"] == resolved) & ports["active"].astype(bool)]
    if on_x.empty:
        return pd.DataFrame(columns=["bus", "carrier", "sign", "output_view", "name"])
    out = on_x.copy()
    out["sign"] = -1.0
    out["output_view"] = "p" + out["port"].astype(int).astype(str)
    return out.rename(columns={"own_carrier": "carrier"})[
        ["bus", "carrier", "sign", "output_view", "name"]
    ]


def _contributions(
    sql: RecordSQL,
    carrier_of_bus: dict[str, str],
    resolved: str,
    transmission_carriers: list[str],
    ports: pd.DataFrame,
) -> pd.DataFrame:
    """Every bus-side contribution, transmission and blank-carrier members excluded.

    Mirrors `n.statistics`' own carrier filter (`Groupers.carrier`,
    `StatisticsAccessor._filter_carrier`): a member whose own `carrier`
    attribute genuinely exists (every type but `Transformer`) and is blank is
    filtered out, while a `Transformer` - which carries no `carrier` attribute
    at all - is never filtered by carrier and keeps its `""` group.
    """
    one_port = _one_port_rows(sql, carrier_of_bus, resolved)
    branch = _branch_rows(ports, resolved)
    combined = pd.concat([one_port, branch], ignore_index=True)
    if combined.empty:
        return combined
    raw_carrier = combined["carrier"]
    excluded = (raw_carrier == "") | raw_carrier.isin(transmission_carriers)
    combined = combined[~excluded].copy()
    combined["carrier"] = combined["carrier"].fillna(value="")
    return combined


def _bus_energy(
    sql: RecordSQL,
    contributions: pd.DataFrame,
    steps_meta: MapFrameSteps,
    snapshot_to_label: dict[object, str],
) -> MapFrameBuses:
    """Per-`(bus, carrier)` energy, one column per returned step.

    A step with no matching output row reads as 0. Rows whose energy is 0 in
    every returned step are dropped.
    """
    if contributions.empty or not steps_meta["start"]:
        return MapFrameBuses(bus=[], carrier=[], energy=[])

    groups = sorted(
        set(zip(contributions["bus"], contributions["carrier"], strict=True))
    )
    parts = []
    for view_name, rows in contributions.groupby("output_view"):
        view = sql.output(str(view_name))
        values = sql.query(f"SELECT name, snapshot, value FROM {view}")  # noqa: S608
        if values.empty:
            continue
        values = values.assign(step_label=values["snapshot"].map(snapshot_to_label))
        values = values.dropna(subset=["step_label"])
        if values.empty:
            continue
        merged = values.merge(
            rows[["name", "bus", "carrier", "sign"]], on="name", how="inner"
        )
        merged["signed"] = merged["value"] * merged["sign"]
        parts.append(merged[["bus", "carrier", "step_label", "signed"]])

    index = pd.MultiIndex.from_tuples(groups, names=["bus", "carrier"])
    if not parts:
        pivot = pd.DataFrame(0.0, index=index, columns=steps_meta["start"])
    else:
        totals = pd.concat(parts, ignore_index=True)
        pivot = totals.pivot_table(
            index=["bus", "carrier"],
            columns="step_label",
            values="signed",
            aggfunc="sum",
        )
        pivot = pivot.reindex(index=index, columns=steps_meta["start"], fill_value=0.0)
        pivot = pivot.fillna(0.0)

    kept = pivot[(pivot != 0.0).any(axis=1)]
    # `energy[k][j]`: outer index is the step, inner the row, so transpose the
    # row-major (bus, carrier) x step matrix `kept` holds.
    return MapFrameBuses(
        bus=[bus for bus, _ in kept.index],
        carrier=[carrier for _, carrier in kept.index],
        energy=[[clean_float(v) for v in column] for column in kept.to_numpy().T],
    )


def _branch_flow(
    sql: RecordSQL,
    member_ports: pd.DataFrame,
    steps_meta: MapFrameSteps,
    snapshot_to_label: dict[object, str],
) -> MapFrameBranches:
    """Per-branch flow (`p0`, averaged over each step), the whole transmission set."""
    active = member_ports["active"].astype(bool)
    transmission = member_ports[(member_ports["x_ports"] > 1) & active].sort_values(
        ["component", "name"]
    )
    if transmission.empty or not steps_meta["start"]:
        return MapFrameBranches(name=[], component=[], carrier=[], flow=[])

    members = list(zip(transmission["component"], transmission["name"], strict=True))
    index = pd.MultiIndex.from_tuples(members, names=["component", "name"])

    view = sql.output("p0")
    values = sql.query(f"SELECT name, snapshot, value FROM {view}")  # noqa: S608
    if not values.empty:
        values = values.assign(step_label=values["snapshot"].map(snapshot_to_label))
        values = values.dropna(subset=["step_label"])
    if values.empty:
        sums = pd.DataFrame(0.0, index=index, columns=steps_meta["start"])
    else:
        merged = values.merge(
            transmission[["component", "name"]], on="name", how="inner"
        )
        pivot = merged.pivot_table(
            index=["component", "name"],
            columns="step_label",
            values="value",
            aggfunc="sum",
        )
        sums = pivot.reindex(index=index, columns=steps_meta["start"], fill_value=0.0)
        sums = sums.fillna(0.0)

    weights = pd.Series(steps_meta["weight"], index=steps_meta["start"])
    averaged = sums.div(weights, axis=1)

    # `flow[k][i]`: outer index is the step, inner the branch row.
    return MapFrameBranches(
        name=list(transmission["name"]),
        component=list(transmission["component"]),
        carrier=[None if pd.isna(v) else str(v) for v in transmission["own_carrier"]],
        flow=[[clean_float(v) for v in column] for column in averaged.to_numpy().T],
    )
