"""The `transmission` plot kind: capacity (a bar over branch carriers) or flow
(a time series of the `generators`-weighted mean `p0`, summed by carrier).

Reads the statistics engine through the map lens' adapter: the transmission
branches are the members with more than one port on the resolved bus carrier,
the same set `network_map_metrics` and `network_map_frames` draw their branch
tables from.
`value="flow"` needs optimization results even though the kind's own
`needs_results` is False (`value="capacity"` never does), so an unsolved
record only fails once a caller actually asks for flow.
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
    BRANCH_TYPES,
    branch_members,
    engine_frame,
    resolve_carrier,
)
from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    PlotStep,
    ResultsRequiredError,
    resolve_step,
)
from pypsa_app.backend.services.plots.options import categorical_bar, time_series
from pypsa_app.backend.services.statistics.support import FLOW_OUTPUTS
from pypsa_app.backend.services.statistics.time import Window

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = ["TransmissionKind"]

_UNIT = "MW"
_CAPACITY_COLUMNS = ["group", "value"]
_FLOW_COLUMNS = ["step", "carrier", "value"]

_CAPACITY_CHARTS = frozenset({"bar", "horizontal_bar"})
_FLOW_CHARTS = frozenset({"line", "area"})


class TransmissionParams(BaseModel):
    """`value="capacity"` allows `bar`/`horizontal_bar`, `"flow"` allows `line`/`area`.

    `chart` defaults per `value` when the caller omits it; an explicit value
    outside the allowed set for `value` is rejected, scoped to the `chart`
    field itself so the 422 detail names it.
    """

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None, json_schema_extra={"role": "bus_carrier"}
    )
    value: Literal["capacity", "flow"] = "capacity"
    step: PlotStep | None = Field(default=None, json_schema_extra={"role": "step"})
    chart: Literal["bar", "horizontal_bar", "line", "area"] = Field(
        default="bar", json_schema_extra={"role": "chart"}
    )

    @model_validator(mode="before")
    @classmethod
    def _default_chart_from_value(cls, data: Any) -> Any:
        if isinstance(data, dict) and "chart" not in data:
            value = data.get("value", "capacity")
            data = {**data, "chart": "bar" if value == "capacity" else "line"}
        return data

    @field_validator("chart")
    @classmethod
    def _check_chart_matches_value(cls, chart: str, info: ValidationInfo) -> str:
        if "value" not in info.data:
            # `value` itself failed validation - skip the cross-check rather
            # than judge `chart` against a guessed default and pile a
            # spurious second error onto the real one.
            return chart
        value = info.data["value"]
        allowed = _CAPACITY_CHARTS if value == "capacity" else _FLOW_CHARTS
        if chart not in allowed:
            msg = f"chart='{chart}' is incompatible with value='{value}'"
            raise ValueError(msg)
        return chart


def _capacity_frame(sql: RecordSQL, params: TransmissionParams) -> pd.DataFrame:
    """Installed first-port capacity of the transmission branches, per carrier."""
    resolved = resolve_carrier(sql, params.bus_carrier)
    if resolved is None:
        return pd.DataFrame(columns=_CAPACITY_COLUMNS)
    members = branch_members(sql, resolved)
    frame, _unit = engine_frame(
        sql,
        "installed_capacity",
        bus_carrier=resolved,
        groupby=["name", "carrier"],
        components=BRANCH_TYPES,
        at_port=0,
    )
    frame = frame.merge(members, on=["component", "name"], how="inner")
    grouped = frame.groupby("carrier", dropna=False)["value"].sum().reset_index()
    grouped = grouped[grouped["value"] != 0].sort_values("value", ascending=False)
    return grouped.rename(columns={"carrier": "group"})[_CAPACITY_COLUMNS].reset_index(
        drop=True
    )


def _flow_frame(sql: RecordSQL, params: TransmissionParams) -> pd.DataFrame:
    """The mean first-port flow of the transmission branches, per carrier and step."""
    if not (sql.outputs & FLOW_OUTPUTS):
        raise ResultsRequiredError
    is_datetime = sql.snapshot_is_timestamp
    resolved = resolve_carrier(sql, params.bus_carrier)
    effective_step = resolve_step(sql, params.step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    steps_meta, labels = step_labels(sql, window)
    steps = steps_meta["start"]
    if resolved is None or not steps:
        frame = pd.DataFrame(columns=_FLOW_COLUMNS)
        frame.attrs["datetime_axis"] = is_datetime
        return frame

    flow, _unit = asked(
        sql,
        "transmission",
        window,
        bus_carrier=resolved,
        groupby=["carrier"],
        components=BRANCH_TYPES,
        groupby_time="mean",
    )
    index = pd.Index(sorted(flow["carrier"].unique()), name="carrier")
    pivot = on_steps(flow, ["carrier"], index, steps_meta, labels)
    kept = pivot[(pivot != 0.0).any(axis=1)]
    melted = kept.reset_index().melt(
        id_vars="carrier", value_vars=steps, var_name="step", value_name="value"
    )
    frame = melted[_FLOW_COLUMNS].reset_index(drop=True)
    frame.attrs["datetime_axis"] = is_datetime
    return frame


def _step_series_option(frame: pd.DataFrame, *, chart: str) -> dict[str, Any]:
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
        unit=_UNIT,
        datetime_axis=datetime_axis,
    )


class TransmissionKind(PlotKind[TransmissionParams]):
    name = "transmission"
    title = "Transmission"
    needs_results = False
    chart_types: tuple[ChartType, ...] = ("bar", "horizontal_bar", "line", "area")
    default_chart: ChartType = "bar"
    params_model = TransmissionParams

    def frame_defaults(self, _params: TransmissionParams) -> FrameDefaults:
        return FrameDefaults(title=self.title, subtitle=None, unit=_UNIT)

    def compute(self, sql: RecordSQL, params: TransmissionParams) -> pd.DataFrame:
        if params.value == "flow":
            return _flow_frame(sql, params)
        return _capacity_frame(sql, params)

    def option(self, frame: pd.DataFrame, params: TransmissionParams) -> dict[str, Any]:
        if params.value == "flow":
            return _step_series_option(frame, chart=params.chart)
        labels = [str(v) for v in frame["group"]]
        values = [float(v) for v in frame["value"]]
        return categorical_bar(
            labels, values, horizontal=params.chart == "horizontal_bar", unit=_UNIT
        )
