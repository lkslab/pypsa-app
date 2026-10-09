"""The four capacity kinds: installed, optimal, expanded, capex.

One shared compute (`_capacity_frame`) reading the statistics engine through
the map lens' adapter (`services.map.metrics`): the engine's metric on the
resolved bus carrier `X`, transmission carriers `T(X)` dropped, plus the
transmission branches counted once, at their first port and own carrier,
unsigned - mirroring `n.statistics.*(at_port="bus0", ...)`. A non-transmission
branch (a conversion link with only one port on `X`) keeps the engine's signed
per-port value, like a one-port injection or withdrawal at that bus.

Grouping by "carrier" or by "bus" sums the same underlying contributions over
a different dimension.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.map.metrics import (
    BRANCH_TYPES,
    bus_side,
    engine_frame,
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.plots.base import ChartType, FrameDefaults, PlotKind
from pypsa_app.backend.services.plots.options import categorical_bar

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = [
    "CapexKind",
    "ExpandedCapacityKind",
    "InstalledCapacityKind",
    "OptimalCapacityKind",
]

_Metric = Literal["installed", "optimal", "expanded", "capex"]

_UNITS: dict[str, str] = {
    "installed": "MW",
    "optimal": "MW",
    "expanded": "MW",
    "capex": "currency",
}

_FRAME_COLUMNS = ["group", "value"]

_ENGINE_METRIC: dict[str, str] = {
    "installed": "installed_capacity",
    "optimal": "optimal_capacity",
    "expanded": "expanded_capacity",
    "capex": "capex",
}


class CapacityParams(BaseModel):
    """Params shared by every capacity kind."""

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None, json_schema_extra={"role": "bus_carrier"}
    )
    group_by: Literal["carrier", "bus"] = "carrier"
    chart: Literal["bar", "horizontal_bar"] = Field(
        default="bar", json_schema_extra={"role": "chart"}
    )


def _capacity_frame(
    sql: RecordSQL, params: CapacityParams, metric: _Metric
) -> pd.DataFrame:
    """`["group", "value"]`, `group` a carrier or a bus per `params.group_by`.

    Empty (no rows) for a record with no buses or no bus carrier at all.
    """
    resolved = resolve_carrier(sql, params.bus_carrier)
    if resolved is None:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    carriers = transmission_carriers(sql, resolved)
    name = _ENGINE_METRIC[metric]
    group = params.group_by
    keys = ["carrier"] if group == "carrier" else ["bus", "carrier"]

    pieces = [bus_side(sql, name, resolved, carriers, keys)[[group, "value"]]]
    if carriers:
        # A transmission branch counts once at its first port, unsigned.
        branch, _unit = engine_frame(
            sql,
            name,
            bus_carrier=resolved,
            groupby=[group],
            components=BRANCH_TYPES,
            carrier=carriers,
            at_port=0,
        )
        pieces.append(branch[[group, "value"]])

    combined = pd.concat(pieces, ignore_index=True)
    grouped = combined.groupby(group, dropna=False)["value"].sum().reset_index()
    grouped = grouped[grouped["value"] != 0].sort_values("value", ascending=False)
    return grouped.rename(columns={group: "group"})[_FRAME_COLUMNS]


def _option(frame: pd.DataFrame, params: CapacityParams, unit: str) -> dict[str, Any]:
    labels = [str(v) for v in frame["group"]]
    values = [float(v) for v in frame["value"]]
    return categorical_bar(
        labels, values, horizontal=params.chart == "horizontal_bar", unit=unit
    )


class _CapacityKind(PlotKind[CapacityParams]):
    """Shared machinery for the four capacity kinds; only identity differs."""

    chart_types: tuple[ChartType, ...] = ("bar", "horizontal_bar")
    default_chart: ChartType = "bar"
    params_model = CapacityParams
    _metric: _Metric
    _subtitle: str | None = None

    def frame_defaults(self, _params: CapacityParams) -> FrameDefaults:
        return FrameDefaults(
            title=self.title, subtitle=self._subtitle, unit=_UNITS[self._metric]
        )

    def compute(self, sql: RecordSQL, params: CapacityParams) -> pd.DataFrame:
        return _capacity_frame(sql, params, self._metric)

    def option(self, frame: pd.DataFrame, params: CapacityParams) -> dict[str, Any]:
        return _option(frame, params, _UNITS[self._metric])


class InstalledCapacityKind(_CapacityKind):
    name = "installed_capacity"
    title = "Installed capacity"
    needs_results = False
    _metric: _Metric = "installed"


class OptimalCapacityKind(_CapacityKind):
    name = "optimal_capacity"
    title = "Optimal capacity"
    needs_results = True
    _metric: _Metric = "optimal"


class ExpandedCapacityKind(_CapacityKind):
    name = "expanded_capacity"
    title = "Expanded capacity"
    needs_results = True
    _metric: _Metric = "expanded"


class CapexKind(_CapacityKind):
    name = "capex"
    title = "Capital expenditure"
    needs_results = True
    _metric: _Metric = "capex"
