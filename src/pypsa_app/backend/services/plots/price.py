"""The `marginal_price` plot kind: mean marginal price of the X buses, per step.

One series, named after the resolved bus carrier, read from the statistics
engine's `prices` metric on that bus carrier, grouped by bus carrier and
weighted by time (the engine's own combination of the X buses and of a step's
snapshots). A step with no price reads as 0, as the engine's step pivot fills it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.map.frames import asked, on_steps, step_labels
from pypsa_app.backend.services.map.metrics import resolve_carrier
from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    PlotStep,
    resolve_step,
)
from pypsa_app.backend.services.plots.options import time_series
from pypsa_app.backend.services.statistics.time import Window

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
    resolved = resolve_carrier(sql, params.bus_carrier)
    if resolved is None:
        return _empty_frame(None)

    is_datetime = sql.snapshot_is_timestamp
    effective_step = resolve_step(sql, params.step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    steps_meta, labels = step_labels(sql, window)
    steps = steps_meta["start"]
    if not steps:
        frame = _empty_frame(resolved)
        frame.attrs["datetime_axis"] = is_datetime
        return frame

    grouped, _unit = asked(
        sql,
        "prices",
        window,
        bus_carrier=resolved,
        groupby=["bus_carrier"],
        weighting="time",
    )
    index = pd.Index([resolved], name="bus_carrier")
    pivot = on_steps(grouped, ["bus_carrier"], index, steps_meta, labels)
    values: list[float | None] = [float(v) for v in pivot.loc[resolved]]
    frame = pd.DataFrame({"step": steps, "value": values})
    frame.attrs["carrier"] = resolved
    frame.attrs["datetime_axis"] = is_datetime
    return frame


def _option(frame: pd.DataFrame) -> dict[str, Any]:
    steps = list(frame["step"])
    values: list[float | None] = [float(v) for v in frame["value"]]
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
