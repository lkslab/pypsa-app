"""The `energy_balance` plot kind: per-step time series, or a per-total bar.

Reads the statistics engine's `energy_balance` through the map lens' adapter
(`services.map.metrics`/`frames`): the same bus-side numbers and
transmission-carrier exclusion `network_map_frames` builds its per-bus energy
table from, grouped by `carrier` alone rather than `(bus, carrier)`.

`per="total"` sums every contribution over the whole horizon (no step)
into a `["group", "value"]` frame, chart is a `categorical_bar`. `per="step"`
buckets by the resolved step into a `["step", "carrier", "value"]` frame,
chart is a `time_series` line/area. The record's true unit (the X buses'
`unit` column, else "MWh") only exists once `compute` has read the record, so
it rides along on the returned frame's own `attrs`: `option` reads it back for
the axis, and `service.render_plot` reads it back too, to override
`frame_defaults`'s generic "MWh" hint so the two never disagree.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

import pandas as pd
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from pypsa_app.backend.services.map.frames import asked, on_steps, step_labels
from pypsa_app.backend.services.map.metrics import (
    bus_energy_unit,
    engine_frame,
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    PlotStep,
    resolve_step,
)
from pypsa_app.backend.services.plots.options import categorical_bar, time_series
from pypsa_app.backend.services.statistics.time import Window

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = ["EnergyBalanceKind"]

_DEFAULT_UNIT = "MWh"
_STEP_COLUMNS = ["step", "carrier", "value"]
_TOTAL_COLUMNS = ["group", "value"]

_STEP_CHARTS = frozenset({"area", "line"})
_TOTAL_CHARTS = frozenset({"bar", "horizontal_bar"})


class EnergyBalanceParams(BaseModel):
    """`per="step"` allows `area`/`line`, `per="total"` allows `bar`/`horizontal_bar`.

    `chart` defaults per `per` when the caller omits it; an explicit value
    outside the allowed set for `per` is rejected, scoped to the `chart`
    field itself so the 422 detail names it.
    """

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None, json_schema_extra={"role": "bus_carrier"}
    )
    per: Literal["step", "total"] = "step"
    step: PlotStep | None = Field(default=None, json_schema_extra={"role": "step"})
    chart: Literal["area", "line", "bar", "horizontal_bar"] = Field(
        default="area", json_schema_extra={"role": "chart"}
    )

    @model_validator(mode="before")
    @classmethod
    def _default_chart_from_per(cls, data: Any) -> Any:
        if isinstance(data, dict) and "chart" not in data:
            per = data.get("per", "step")
            data = {**data, "chart": "area" if per == "step" else "bar"}
        return data

    @field_validator("chart")
    @classmethod
    def _check_chart_matches_per(cls, chart: str, info: ValidationInfo) -> str:
        if "per" not in info.data:
            # `per` itself failed validation - skip the cross-check rather
            # than judge `chart` against a guessed default and pile a
            # spurious second error onto the real one.
            return chart
        per = info.data["per"]
        allowed = _STEP_CHARTS if per == "step" else _TOTAL_CHARTS
        if chart not in allowed:
            msg = f"chart='{chart}' is incompatible with per='{per}'"
            raise ValueError(msg)
        return chart


def _empty_frame(columns: list[str], unit: str) -> pd.DataFrame:
    frame = pd.DataFrame(columns=columns)
    frame.attrs["unit"] = unit
    return frame


def _total_frame(
    sql: RecordSQL, resolved: str, carriers: list[str]
) -> tuple[pd.DataFrame, str]:
    """`(frame, unit)`: the engine's energy balance per carrier over the horizon."""
    frame, _unit = engine_frame(
        sql, "energy_balance", bus_carrier=resolved, groupby=["carrier"]
    )
    frame = frame[~frame["carrier"].isin(carriers)]
    totals = frame.groupby("carrier")["value"].sum().reset_index()
    totals = totals[totals["value"] != 0].sort_values("value", ascending=False)
    shaped = totals.rename(columns={"carrier": "group"})[_TOTAL_COLUMNS]
    return shaped.reset_index(drop=True), bus_energy_unit(sql, resolved)


def _step_frame(
    sql: RecordSQL,
    resolved: str,
    carriers: list[str],
    params: EnergyBalanceParams,
    *,
    is_datetime: bool,
) -> tuple[pd.DataFrame, str] | None:
    """`None` when the horizon has no steps to bucket into."""
    effective_step = resolve_step(sql, params.step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    steps_meta, labels = step_labels(sql, window)
    steps = steps_meta["start"]
    if not steps:
        return None

    frame, _unit = asked(
        sql, "energy_balance", window, bus_carrier=resolved, groupby=["carrier"]
    )
    frame = frame[~frame["carrier"].isin(carriers)]
    index = pd.Index(sorted(frame["carrier"].unique()), name="carrier")
    pivot = on_steps(frame, ["carrier"], index, steps_meta, labels)
    kept = pivot[(pivot != 0.0).any(axis=1)]
    melted = kept.reset_index().melt(
        id_vars="carrier", value_vars=steps, var_name="step", value_name="value"
    )
    shaped = melted[_STEP_COLUMNS].reset_index(drop=True)
    shaped.attrs["datetime_axis"] = is_datetime
    return shaped, bus_energy_unit(sql, resolved)


def _energy_balance_frame(sql: RecordSQL, params: EnergyBalanceParams) -> pd.DataFrame:
    columns = _STEP_COLUMNS if params.per == "step" else _TOTAL_COLUMNS
    resolved = resolve_carrier(sql, params.bus_carrier)
    if resolved is None:
        return _empty_frame(columns, _DEFAULT_UNIT)
    carriers = transmission_carriers(sql, resolved)

    if params.per == "total":
        frame, unit = _total_frame(sql, resolved, carriers)
    else:
        stepped = _step_frame(
            sql,
            resolved,
            carriers,
            params,
            is_datetime=sql.snapshot_is_timestamp,
        )
        if stepped is None:
            return _empty_frame(columns, bus_energy_unit(sql, resolved))
        frame, unit = stepped
    frame.attrs["unit"] = unit
    return frame


def _step_series_option(
    frame: pd.DataFrame, *, unit: str, chart: str
) -> dict[str, Any]:
    steps = list(dict.fromkeys(frame["step"]))
    groups = sorted(frame["carrier"].unique())
    by_group = {
        group: dict(zip(rows["step"], rows["value"], strict=True))
        for group, rows in frame.groupby("carrier")
    }
    series = [
        (group, [by_group[group].get(step) for step in steps]) for group in groups
    ]
    datetime_axis = bool(frame.attrs.get("datetime_axis", True))
    return time_series(
        steps,
        series,
        kind=cast("Literal['line', 'area']", chart),
        unit=unit,
        datetime_axis=datetime_axis,
    )


def _total_bar_option(frame: pd.DataFrame, *, unit: str, chart: str) -> dict[str, Any]:
    labels = [str(v) for v in frame["group"]]
    values = [float(v) for v in frame["value"]]
    return categorical_bar(
        labels, values, horizontal=chart == "horizontal_bar", unit=unit
    )


class EnergyBalanceKind(PlotKind[EnergyBalanceParams]):
    name = "energy_balance"
    title = "Energy balance"
    needs_results = True
    chart_types: tuple[ChartType, ...] = ("area", "line", "bar", "horizontal_bar")
    default_chart: ChartType = "area"
    params_model = EnergyBalanceParams

    def frame_defaults(self, _params: EnergyBalanceParams) -> FrameDefaults:
        return FrameDefaults(title=self.title, subtitle=None, unit=_DEFAULT_UNIT)

    def compute(self, sql: RecordSQL, params: EnergyBalanceParams) -> pd.DataFrame:
        return _energy_balance_frame(sql, params)

    def option(
        self, frame: pd.DataFrame, params: EnergyBalanceParams
    ) -> dict[str, Any]:
        unit = str(frame.attrs.get("unit", _DEFAULT_UNIT))
        if params.per == "total":
            return _total_bar_option(frame, unit=unit, chart=params.chart)
        return _step_series_option(frame, unit=unit, chart=params.chart)
