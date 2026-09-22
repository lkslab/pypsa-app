"""The `energy_balance` plot kind: per-step time series, or a per-total bar.

Reuses `statistics.frames`' own contribution machinery (`contributions`,
`grouped_output_sum`, `energy_unit`) - the same bus-side one-port/branch
contributions and transmission-carrier exclusion `network_map_frames` builds
its per-bus energy table from, aggregated to `carrier` alone rather than
`(bus, carrier)`.

`per="total"` sums every contribution over the whole horizon (one bucket, the
finest "snapshot" step so the query stays a plain `grouped_output_sum` call)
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

from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    automatic_step,
)
from pypsa_app.backend.services.plots.options import categorical_bar, time_series
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.frames import (
    contributions,
    energy_unit,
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
    step: Step | None = Field(default=None, json_schema_extra={"role": "step"})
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


def _resolved_context(
    sql: RecordSQL, bus_carrier: str | None
) -> tuple[str, dict[str, str], pd.DataFrame, list[str], str] | None:
    """`(resolved, carrier_of_bus, ports, transmission_carriers, unit)`.

    `None` if the record has no buses or no bus carrier at all.
    """
    if "Bus" not in sql.components:
        return None
    buses = sql.query(f"SELECT name, carrier, unit FROM {sql.static('Bus')}")  # noqa: S608
    names = sorted(buses["carrier"].dropna().unique())
    if not names:
        return None
    resolved = resolve_bus_carrier(names, bus_carrier)
    carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
    unit = energy_unit(buses, resolved)
    ports = branch_ports(sql, carrier_of_bus, nyears=1.0)
    member_ports = member_port_counts(ports, resolved)
    transmitting = member_ports.loc[member_ports["x_ports"] > 1, "own_carrier"]
    transmission_carriers = sorted(transmitting.dropna().unique())
    return resolved, carrier_of_bus, ports, transmission_carriers, unit


def _grouped_by_carrier(
    sql: RecordSQL, contrib: pd.DataFrame, window: Window
) -> pd.DataFrame:
    """`(step_start, carrier, value)`, every contributing output view summed."""
    parts = [
        grouped_output_sum(sql, str(view_name), rows, ["carrier"], window)
        for view_name, rows in contrib.groupby("output_view")
    ]
    if not parts:
        return pd.DataFrame(columns=["step_start", "carrier", "value"])
    return pd.concat(parts, ignore_index=True)


def _total_frame(
    sql: RecordSQL, contrib: pd.DataFrame, *, is_datetime: bool
) -> pd.DataFrame:
    window = Window(is_datetime=is_datetime, step="snapshot", start=None, end=None)
    grouped = _grouped_by_carrier(sql, contrib, window)
    totals = grouped.groupby("carrier")["value"].sum().reset_index()
    totals = totals[totals["value"] != 0].sort_values("value", ascending=False)
    return totals.rename(columns={"carrier": "group"})[_TOTAL_COLUMNS].reset_index(
        drop=True
    )


def _step_frame(
    sql: RecordSQL,
    contrib: pd.DataFrame,
    params: EnergyBalanceParams,
    *,
    is_datetime: bool,
) -> pd.DataFrame | None:
    """`None` when the horizon has no steps to bucket into."""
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
        return None

    grouped = _grouped_by_carrier(sql, contrib, window)
    carriers = sorted(contrib["carrier"].unique())
    index = pd.Index(carriers, name="carrier")
    if grouped.empty:
        pivot = pd.DataFrame(0.0, index=index, columns=steps)
    else:
        labelled = grouped.assign(
            step_label=grouped["step_start"].map(step_start_to_label)
        ).dropna(subset=["step_label"])
        if labelled.empty:
            pivot = pd.DataFrame(0.0, index=index, columns=steps)
        else:
            pivot = (
                labelled.pivot_table(
                    index="carrier", columns="step_label", values="value", aggfunc="sum"
                )
                .reindex(index=index, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )

    kept = pivot[(pivot != 0.0).any(axis=1)]
    melted = kept.reset_index().melt(
        id_vars="carrier", value_vars=steps, var_name="step", value_name="value"
    )
    frame = melted[_STEP_COLUMNS].reset_index(drop=True)
    frame.attrs["datetime_axis"] = is_datetime
    return frame


def _energy_balance_frame(sql: RecordSQL, params: EnergyBalanceParams) -> pd.DataFrame:
    columns = _STEP_COLUMNS if params.per == "step" else _TOTAL_COLUMNS
    context = _resolved_context(sql, params.bus_carrier)
    if context is None:
        return _empty_frame(columns, _DEFAULT_UNIT)
    resolved, carrier_of_bus, ports, transmission_carriers, unit = context

    contrib = contributions(sql, carrier_of_bus, resolved, transmission_carriers, ports)
    if contrib.empty:
        return _empty_frame(columns, unit)

    is_datetime = sql.snapshot_is_timestamp
    if params.per == "total":
        frame = _total_frame(sql, contrib, is_datetime=is_datetime)
    else:
        frame = _step_frame(sql, contrib, params, is_datetime=is_datetime)
        if frame is None:
            return _empty_frame(columns, unit)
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
        return FrameDefaults(
            title=self.title, subtitle="Unit snapshot weights", unit=_DEFAULT_UNIT
        )

    def compute(self, sql: RecordSQL, params: EnergyBalanceParams) -> pd.DataFrame:
        return _energy_balance_frame(sql, params)

    def option(
        self, frame: pd.DataFrame, params: EnergyBalanceParams
    ) -> dict[str, Any]:
        unit = str(frame.attrs.get("unit", _DEFAULT_UNIT))
        if params.per == "total":
            return _total_bar_option(frame, unit=unit, chart=params.chart)
        return _step_series_option(frame, unit=unit, chart=params.chart)
