"""The `marginal_price` plot kind: mean marginal price of the X buses, per step.

One series, named after the resolved bus carrier, over
`output_marginal_price` joined to the X-bus member rows - the same
UNNEST-CTE member-rows pattern `statistics.sources._member_rows_cte` uses for a
source's per-step values, specialised to Bus's own long output view (no
connection join, `o.name` is already the bus name).

Averaged in two stages, never a single flat `AVG` over every (bus, snapshot)
row: a bus with no row for a given snapshot (an unassigned dual) would
otherwise change how many rows a snapshot contributes to the bucket average,
silently reweighting it. `per_snapshot` first averages across the X buses
that do have a row at each snapshot, then the outer query averages those
per-snapshot means across the bucket - matching
`n.buses_t.marginal_price[X].mean(axis=1).resample(step).mean()`, which
skips a missing bus the same way. The outer mean is weighted by the
`generators` snapshot weighting, so a bucket of unequally weighted snapshots
averages by the hours each stands for.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    PlotStep,
    resolve_step,
)
from pypsa_app.backend.services.plots.options import time_series
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.geo import resolve_bus_carrier
from pypsa_app.backend.services.statistics.time import (
    Window,
    bucketed_axis,
    steps_metadata,
)

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = ["MarginalPriceKind"]

_UNIT = "currency/MWh"
_COLUMNS = ["step", "value"]


class MarginalPriceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None, json_schema_extra={"role": "bus_carrier"}
    )
    step: PlotStep | None = Field(default=None, json_schema_extra={"role": "step"})
    chart: Literal["line"] = Field(default="line", json_schema_extra={"role": "chart"})


def _empty_frame(carrier: str | None) -> pd.DataFrame:
    frame = pd.DataFrame(columns=_COLUMNS)
    frame.attrs["carrier"] = carrier
    return frame


def _marginal_price_frame(sql: RecordSQL, params: MarginalPriceParams) -> pd.DataFrame:
    if "Bus" not in sql.components:
        return _empty_frame(None)
    buses = sql.query(f"SELECT name, carrier FROM {sql.static('Bus')}")  # noqa: S608
    names = sorted(buses["carrier"].dropna().unique())
    if not names:
        return _empty_frame(None)
    resolved = resolve_bus_carrier(names, params.bus_carrier)
    x_buses = sorted(buses.loc[buses["carrier"] == resolved, "name"])
    if not x_buses:
        return _empty_frame(resolved)

    is_datetime = sql.snapshot_is_timestamp
    effective_step = resolve_step(sql, params.step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    bucketed = bucketed_axis(sql, window)
    steps_meta, step_start_to_label = steps_metadata(bucketed, window)
    steps = steps_meta["start"]
    if not steps:
        frame = _empty_frame(resolved)
        frame.attrs["datetime_axis"] = is_datetime
        return frame

    view = sql.output("marginal_price")
    rows = [{"name": name} for name in x_buses]
    outer_step_expr = time.step_expr("p.snapshot", window)
    where, bind = time.window_conditions("o.snapshot", window)
    null_guard = "o.snapshot IS NOT NULL"
    condition = f"{where} AND {null_guard}" if where else f"WHERE {null_guard}"
    query = (
        "WITH members AS (SELECT r.name AS name FROM (SELECT UNNEST($rows) AS r)), "  # noqa: S608
        f"per_snapshot AS (SELECT o.snapshot AS snapshot, AVG(o.value) AS value "
        f"FROM {view} o JOIN members m ON o.name = m.name {condition} "
        "GROUP BY o.snapshot) "
        f"SELECT {outer_step_expr} AS step_start, "
        "SUM(p.value * w.generators) / SUM(w.generators) AS value "
        f"FROM per_snapshot p JOIN {sql.snapshot_weightings} w "
        "ON p.snapshot = w.snapshot GROUP BY step_start"
    )
    bind["rows"] = rows
    grouped = sql.query(query, bind)

    by_step: dict[str, float] = {}
    if not grouped.empty:
        labelled = grouped.assign(
            step_label=grouped["step_start"].map(step_start_to_label)
        ).dropna(subset=["step_label"])
        by_step = dict(zip(labelled["step_label"], labelled["value"], strict=True))

    values = [by_step.get(step) for step in steps]
    frame = pd.DataFrame({"step": steps, "value": values})
    frame.attrs["carrier"] = resolved
    frame.attrs["datetime_axis"] = is_datetime
    return frame


def _option(frame: pd.DataFrame) -> dict[str, Any]:
    steps = list(frame["step"])
    values = [None if pd.isna(v) else float(v) for v in frame["value"]]
    carrier = frame.attrs.get("carrier") or "price"
    datetime_axis = bool(frame.attrs.get("datetime_axis", True))
    return time_series(
        steps,
        [(str(carrier), values)],
        kind="line",
        unit=_UNIT,
        datetime_axis=datetime_axis,
    )


class MarginalPriceKind(PlotKind[MarginalPriceParams]):
    name = "marginal_price"
    title = "Marginal price"
    needs_results = True
    chart_types: tuple[ChartType, ...] = ("line",)
    default_chart: ChartType = "line"
    params_model = MarginalPriceParams

    def frame_defaults(self, _params: MarginalPriceParams) -> FrameDefaults:
        return FrameDefaults(title=self.title, subtitle=None, unit=_UNIT)

    def compute(self, sql: RecordSQL, params: MarginalPriceParams) -> pd.DataFrame:
        return _marginal_price_frame(sql, params)

    def option(
        self, frame: pd.DataFrame, _params: MarginalPriceParams
    ) -> dict[str, Any]:
        return _option(frame)
