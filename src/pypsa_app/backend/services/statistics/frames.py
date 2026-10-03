"""The map lens' time-varying metrics: energy balance per bus, flow per branch.

Pure pandas over `services.record.record_sql`, mirroring `metrics`'s
port-table pattern and reusing its `branch_ports`/`member_port_counts` so the
transmission branch set stays one definition. Never builds a `pypsa.Network`.

Vocabulary, matching the parity contract this module is built against (see
`.docs/map-time/shared.md`). `X` is the resolved bus carrier, `T(X)` its
transmission carriers. Per snapshot, a one-port member contributes at its
attached `X` bus with its own `sign` column, reading the `p` output. A branch
member contributes at each of its ports on an `X` bus with sign -1, reading
`p{k}`, `k` being that port's 0-based position by connection `order_key`.
Members whose own carrier is in `T(X)` are excluded from the bus side.

A step is one of `"all"`, `"M"`, `"W"`, `"D"`, `"snapshot"`. Its `energy` is the sum of
the bus-side value times its snapshot weighting, over its snapshots: `stores`
for a `Store`/`StorageUnit`, `generators` for everything else. Its `flow` is
the `generators`-weighted mean of `p0` over its snapshots. A record whose
snapshot axis is not a timestamp supports only `"all"` and `"snapshot"`. A
multi-period or stochastic record is refused (`support`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

import pandas as pd

from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.geo import (
    UnknownBusCarrierError,
    resolve_bus_carrier,
)
from pypsa_app.backend.services.statistics.metrics import (
    ONE_PORT_COMPONENTS,
    branch_ports,
    member_port_counts,
)
from pypsa_app.backend.services.statistics.support import require_flat_record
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
    "FLOW_OUTPUTS",
    "MapFrameBranches",
    "MapFrameBuses",
    "MapFrameSteps",
    "MapFrames",
    "MapHorizon",
    "Step",
    "UnknownBusCarrierError",
    "contributions",
    "energy_unit",
    "grouped_output_sum",
    "network_map_frames",
]

# A record holding either output means it was solved: `p` for one-port
# members, `p0` for branch ports. Deliberately narrower than
# `metrics.RESULT_OUTPUTS` (which also covers `*_nom_opt`) - never merge
# the two, they answer different questions ("was it solved at all" here vs.
# "does it carry an optimized nominal value" there).
FLOW_OUTPUTS = frozenset({"p", "p0"})

# The snapshot weighting column a member's energy reads: storage components
# weigh by `stores`, everything else by `generators`.
_STORAGE_COMPONENTS = frozenset({"Store", "StorageUnit"})

# `metrics.ONE_PORT_COMPONENTS` omits Load, which has no nominal-capacity
# attribute, but energy balance needs it, with its own `sign` of -1.
_ONE_PORT_COMPONENTS = (*ONE_PORT_COMPONENTS, "Load")


_ROW_COLUMNS = ["bus", "carrier", "sign", "output_view", "name", "weighting"]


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
        axis = time.axis(sql)
        horizon = time.horizon(axis, is_datetime=is_datetime)
        effective_step = time.effective_step(step, is_datetime=is_datetime)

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
        units = {"energy_balance": energy_unit(buses, resolved), "flow": "MW"}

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

        window = Window(
            is_datetime=is_datetime, step=effective_step, start=start, end=end
        )
        bucketed = bucketed_axis(sql, window)
        steps_meta, step_start_to_label = steps_metadata(bucketed, window)

        contributions_ = contributions(
            sql, carrier_of_bus, resolved, transmission_carriers, ports
        )
        buses_frame = _bus_energy(
            sql, contributions_, steps_meta, step_start_to_label, window
        )
        branches_frame = _branch_flow(
            sql, member_ports, steps_meta, step_start_to_label, window
        )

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


def energy_unit(buses: pd.DataFrame, resolved: str) -> str:
    """The single distinct non-empty `unit` of the `X` buses, else `"MWh"`."""
    on_x = buses.loc[buses["carrier"] == resolved, "unit"]
    units = sorted({value for value in on_x if isinstance(value, str) and value})
    return units[0] if len(units) == 1 else "MWh"


def grouped_output_sum(
    sql: RecordSQL,
    output_view: str,
    members: pd.DataFrame,
    group_columns: list[str],
    window: Window,
) -> pd.DataFrame:
    """`(step_start, *group_columns, value)`, `SUM(o.value * m.sign * w)` in DuckDB.

    `w` is the snapshot weighting column each member's `weighting` names
    (`stores` or `generators`). `members` carries `name`, `sign`, `weighting`
    and every column in `group_columns`,
    passed through as a bound `LIST<STRUCT>` and unnested rather than
    materialising the whole output view into pandas. The join is restricted to
    `members`' own names, since the output view holds every type's rows.
    Empty when `members` has no rows.
    """
    if members.empty:
        return pd.DataFrame(columns=["step_start", *group_columns, "value"])
    view = sql.output(output_view)
    # `group_columns` may already include `name` (the branch side groups by
    # `(component, name)`), so dedupe while keeping a stable column order.
    member_columns = list(dict.fromkeys(("name", "sign", "weighting", *group_columns)))
    struct_select = ", ".join(f"r.{column} AS {column}" for column in member_columns)
    group_select = ", ".join(f"m.{column}" for column in group_columns)
    step_expr = time.step_expr("o.snapshot", window)
    where, params = time.window_conditions("o.snapshot", window)
    params["rows"] = members[member_columns].to_dict("records")
    query = (
        f"WITH members AS (SELECT {struct_select} "  # noqa: S608
        "FROM (SELECT UNNEST($rows) AS r)) "
        f"SELECT {step_expr} AS step_start, {group_select}, "
        "SUM(o.value * m.sign * CASE m.weighting "
        "WHEN 'stores' THEN w.stores ELSE w.generators END) AS value "
        f"FROM {view} o JOIN members m ON o.name = m.name "
        f"JOIN {sql.snapshot_weightings} w ON o.snapshot = w.snapshot "
        f"{where} GROUP BY step_start, {group_select}"
    )
    return sql.query(query, params)


def _one_port_rows(
    sql: RecordSQL, carrier_of_bus: dict[str, str], resolved: str
) -> pd.DataFrame:
    """`(bus, carrier, sign, output_view, name, weighting)` rows, one per active
    `X`-bus port.

    Every one-port member reads the `p` output. `output_view` is carried as a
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
        merged = merged[merged["bus"].map(carrier_of_bus) == resolved]
        merged = merged[merged["active"].astype(bool)]
        merged["output_view"] = "p"
        merged["weighting"] = (
            "stores" if component in _STORAGE_COMPONENTS else "generators"
        )
        frames.append(merged[_ROW_COLUMNS])
    if not frames:
        return pd.DataFrame(columns=_ROW_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _branch_rows(ports: pd.DataFrame, resolved: str) -> pd.DataFrame:
    """`(bus, carrier, sign, output_view, name, weighting)` rows, one per active
    port on X.

    `sign` is always -1 and `output_view` is `p{port}`, the port's 0-based
    position by connection `order_key`.
    """
    on_x = ports[(ports["bus_carrier"] == resolved) & ports["active"].astype(bool)]
    if on_x.empty:
        return pd.DataFrame(columns=_ROW_COLUMNS)
    out = on_x.copy()
    out["sign"] = -1.0
    out["output_view"] = "p" + out["port"].astype(int).astype(str)
    return out.rename(columns={"own_carrier": "carrier"})[_ROW_COLUMNS]


def contributions(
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


def _pivot_grouped(
    grouped: pd.DataFrame,
    step_start_to_label: dict[object, str],
    *,
    index_columns: list[str],
    index: pd.MultiIndex,
    steps: list[str],
) -> pd.DataFrame:
    """`grouped` (`step_start`, *index_columns*, `value`) labelled and pivoted.

    Reindexed to the full `index` x `steps` grid, missing combinations 0.
    """
    if grouped.empty:
        return pd.DataFrame(0.0, index=index, columns=steps)
    labelled = grouped.assign(
        step_label=grouped["step_start"].map(step_start_to_label)
    ).dropna(subset=["step_label"])
    if labelled.empty:
        return pd.DataFrame(0.0, index=index, columns=steps)
    pivot = labelled.pivot_table(
        index=index_columns, columns="step_label", values="value", aggfunc="sum"
    )
    return pivot.reindex(index=index, columns=steps, fill_value=0.0).fillna(0.0)


def _bus_energy(
    sql: RecordSQL,
    contributions: pd.DataFrame,
    steps_meta: MapFrameSteps,
    step_start_to_label: dict[object, str],
    window: Window,
) -> MapFrameBuses:
    """Per-`(bus, carrier)` energy, one column per returned step.

    Each output view contributing to the bus side is aggregated in DuckDB,
    grouped by `(step_start, bus, carrier)`, rather than pulled whole into
    pandas. A step with no matching output row reads as 0. Rows whose energy
    is 0 in every returned step are dropped.
    """
    if contributions.empty or not steps_meta["start"]:
        return MapFrameBuses(bus=[], carrier=[], energy=[])

    groups = sorted(
        set(zip(contributions["bus"], contributions["carrier"], strict=True))
    )
    index = pd.MultiIndex.from_tuples(groups, names=["bus", "carrier"])
    parts = [
        grouped_output_sum(sql, str(view_name), rows, ["bus", "carrier"], window)
        for view_name, rows in contributions.groupby("output_view")
    ]
    grouped = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=[])
    pivot = _pivot_grouped(
        grouped,
        step_start_to_label,
        index_columns=["bus", "carrier"],
        index=index,
        steps=steps_meta["start"],
    )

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
    step_start_to_label: dict[object, str],
    window: Window,
) -> MapFrameBranches:
    """Per-branch flow (`p0`, `generators`-weighted mean over each step).

    The whole transmission set. `p0` is aggregated in DuckDB, grouped by
    `(step_start, component, name)`, rather than pulled whole into pandas.
    """
    active = member_ports["active"].astype(bool)
    transmission = member_ports[(member_ports["x_ports"] > 1) & active].sort_values(
        ["component", "name"]
    )
    if transmission.empty or not steps_meta["start"]:
        return MapFrameBranches(name=[], component=[], carrier=[], flow=[])

    members = list(zip(transmission["component"], transmission["name"], strict=True))
    index = pd.MultiIndex.from_tuples(members, names=["component", "name"])

    rows = transmission[["component", "name"]].assign(sign=1.0, weighting="generators")
    grouped = grouped_output_sum(sql, "p0", rows, ["component", "name"], window)
    sums = _pivot_grouped(
        grouped,
        step_start_to_label,
        index_columns=["component", "name"],
        index=index,
        steps=steps_meta["start"],
    )

    weights = pd.Series(steps_meta["weight"], index=steps_meta["start"])
    averaged = sums.div(weights, axis=1)

    # `flow[k][i]`: outer index is the step, inner the branch row.
    return MapFrameBranches(
        name=list(transmission["name"]),
        component=list(transmission["component"]),
        carrier=[None if pd.isna(v) else str(v) for v in transmission["own_carrier"]],
        flow=[[clean_float(v) for v in column] for column in averaged.to_numpy().T],
    )
