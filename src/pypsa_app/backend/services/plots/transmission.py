"""The `transmission` plot kind: capacity (a bar over branch carriers) or flow
(a time series of mean `p0`, summed by carrier).

Reuses `statistics.metrics.branch_ports`/`member_port_counts` for the transmission
branch set - members with more than one port on the resolved bus carrier,
`x_ports > 1` - the same set `statistics.frames`'s own branch table draws from.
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

from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    ResultsRequiredError,
    automatic_step,
)
from pypsa_app.backend.services.plots.options import categorical_bar, time_series
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.frames import (
    FLOW_OUTPUTS,
    grouped_output_sum,
)
from pypsa_app.backend.services.statistics.geo import resolve_bus_carrier
from pypsa_app.backend.services.statistics.metrics import (
    branch_ports,
    member_port_counts,
)
from pypsa_app.backend.services.statistics.time import (
    Step,
    Window,
    bucketed_axis,
    steps_metadata,
)

if TYPE_CHECKING:
    from pypsa_app.backend.services.record import RecordSQL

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
    step: Step | None = Field(default=None, json_schema_extra={"role": "step"})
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


def _member_ports(sql: RecordSQL, bus_carrier: str | None) -> tuple[pd.DataFrame, bool]:
    """`(member_ports, buses_present)`.

    `member_ports` is empty when the record has no buses at all.
    """
    if "Bus" not in sql.components:
        return pd.DataFrame(), False
    buses = sql.query(f"SELECT name, carrier FROM {sql.static('Bus')}")  # noqa: S608
    names = sorted(buses["carrier"].dropna().unique())
    if not names:
        return pd.DataFrame(), False
    resolved = resolve_bus_carrier(names, bus_carrier)
    carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
    ports = branch_ports(sql, carrier_of_bus, nyears=1.0)
    member_ports = member_port_counts(ports, resolved)
    return member_ports, True


def _transmission_members(member_ports: pd.DataFrame) -> pd.DataFrame:
    if member_ports.empty:
        return member_ports
    active = member_ports["active"].astype(bool)
    transmission = member_ports[(member_ports["x_ports"] > 1) & active].copy()
    transmission["own_carrier"] = transmission["own_carrier"].fillna(value="")
    return transmission


def _capacity_frame(sql: RecordSQL, params: TransmissionParams) -> pd.DataFrame:
    member_ports, _buses_present = _member_ports(sql, params.bus_carrier)
    transmission = _transmission_members(member_ports)
    if transmission.empty:
        return pd.DataFrame(columns=_CAPACITY_COLUMNS)
    grouped = (
        transmission.groupby("own_carrier", dropna=False)["nom"].sum().reset_index()
    )
    grouped = grouped[grouped["nom"] != 0].sort_values("nom", ascending=False)
    return grouped.rename(columns={"own_carrier": "group", "nom": "value"})[
        _CAPACITY_COLUMNS
    ].reset_index(drop=True)


def _flow_frame(sql: RecordSQL, params: TransmissionParams) -> pd.DataFrame:
    if not (sql.outputs & FLOW_OUTPUTS):
        raise ResultsRequiredError
    member_ports, _buses_present = _member_ports(sql, params.bus_carrier)
    transmission = _transmission_members(member_ports)
    if transmission.empty:
        frame = pd.DataFrame(columns=_FLOW_COLUMNS)
        frame.attrs["datetime_axis"] = sql.snapshot_is_timestamp
        return frame

    is_datetime = sql.snapshot_is_timestamp
    step = params.step
    if step is None:
        horizon = time.horizon(time.axis(sql), is_datetime=is_datetime)
        step = automatic_step(horizon, is_datetime=is_datetime)
    effective_step = time.effective_step(step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    bucketed = bucketed_axis(sql, window)
    steps_meta, step_start_to_label = steps_metadata(bucketed, window)
    steps = steps_meta["start"]
    if not steps:
        frame = pd.DataFrame(columns=_FLOW_COLUMNS)
        frame.attrs["datetime_axis"] = is_datetime
        return frame

    rows = transmission[["name", "own_carrier"]].assign(sign=1.0)
    grouped = grouped_output_sum(sql, "p0", rows, ["own_carrier"], window)
    carriers = sorted(transmission["own_carrier"].unique())
    index = pd.Index(carriers, name="own_carrier")
    if grouped.empty:
        sums = pd.DataFrame(0.0, index=index, columns=steps)
    else:
        labelled = grouped.assign(
            step_label=grouped["step_start"].map(step_start_to_label)
        ).dropna(subset=["step_label"])
        if labelled.empty:
            sums = pd.DataFrame(0.0, index=index, columns=steps)
        else:
            sums = (
                labelled.pivot_table(
                    index="own_carrier",
                    columns="step_label",
                    values="value",
                    aggfunc="sum",
                )
                .reindex(index=index, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )

    weights = pd.Series(steps_meta["weight"], index=steps)
    averaged = sums.div(weights, axis=1)
    kept = averaged[(averaged != 0.0).any(axis=1)]
    melted = kept.reset_index().melt(
        id_vars="own_carrier", value_vars=steps, var_name="step", value_name="value"
    )
    renamed = melted.rename(columns={"own_carrier": "carrier"})
    frame = renamed[_FLOW_COLUMNS].reset_index(drop=True)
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
