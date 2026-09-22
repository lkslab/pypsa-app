"""The four capacity kinds: installed, optimal, expanded, capex.

One shared compute (`_capacity_frame`) reusing the map lens' own machinery
(`services.statistics.metrics`) - the same bus-side one-port/branch contributions and
the same transmission classification `network_map_metrics` builds its per-bus
table from, just aggregated to one flat `group, value` frame instead of a
per-bus/per-branch payload.

A transmission branch member (more than one port on the resolved bus
carrier, `X`) is counted once, at its first port's bus and its own carrier,
unsigned - mirroring `n.statistics.*(at_port="bus0", groupby=[...])`, which
reads a branch's own nominal/capex value once regardless of how many of its
ports sit on `X`, never the signed per-port value the map's bus table uses to
show net direction. A non-transmission branch (a conversion link with only
one port on `X`, such as an electrolyser) keeps that signed per-port value,
since it genuinely acts like a one-port injection/withdrawal at that bus - the
same convention `network_map_metrics` follows.

Grouping by "carrier" or by "bus" sums the same underlying set of
contributions over a different dimension, so the grand total is identical
either way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.plots.base import ChartType, FrameDefaults, PlotKind
from pypsa_app.backend.services.plots.options import categorical_bar
from pypsa_app.backend.services.statistics.geo import resolve_bus_carrier
from pypsa_app.backend.services.statistics.metrics import (
    branch_contributions,
    branch_ports,
    expanded_gate,
    member_port_counts,
    one_port_contributions,
)

if TYPE_CHECKING:
    from pypsa_app.backend.services.record import RecordSQL

__all__ = [
    "CapexKind",
    "ExpandedCapacityKind",
    "InstalledCapacityKind",
    "OptimalCapacityKind",
]

_HOURS_PER_YEAR = 8760

_Metric = Literal["installed", "optimal", "expanded", "capex"]

_UNITS: dict[str, str] = {
    "installed": "MW",
    "optimal": "MW",
    "expanded": "MW",
    "capex": "currency",
}

_FRAME_COLUMNS = ["group", "value"]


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
    if "Bus" not in sql.components:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    buses = sql.query(f"SELECT name, carrier FROM {sql.static('Bus')}")  # noqa: S608
    names = sorted(buses["carrier"].dropna().unique())
    if not names:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    resolved = resolve_bus_carrier(names, params.bus_carrier)

    carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
    nyears = sql.snapshot_count / _HOURS_PER_YEAR
    ports = branch_ports(sql, carrier_of_bus, nyears)
    member_ports = member_port_counts(ports, resolved)
    transmitting = member_ports.loc[member_ports["x_ports"] > 1, "own_carrier"]
    transmission_carriers = sorted(transmitting.dropna().unique())

    bus_side = _bus_side(
        sql, carrier_of_bus, ports, resolved, transmission_carriers, nyears, metric
    )
    branch_side = _branch_side(ports, member_ports, resolved, metric)

    combined = pd.concat([bus_side, branch_side], ignore_index=True)
    if combined.empty:
        return pd.DataFrame(columns=_FRAME_COLUMNS)

    group_col = "carrier" if params.group_by == "carrier" else "bus"
    grouped = combined.groupby(group_col, dropna=False)["value"].sum().reset_index()
    grouped = grouped[grouped["value"] != 0]
    grouped = grouped.sort_values("value", ascending=False)
    return grouped.rename(columns={group_col: "group"})[_FRAME_COLUMNS]


def _bus_side(
    sql: RecordSQL,
    carrier_of_bus: dict[str, str],
    ports: pd.DataFrame,
    resolved: str,
    transmission_carriers: list[str],
    nyears: float,
    metric: _Metric,
) -> pd.DataFrame:
    """Non-transmission contributions, one row per (bus, carrier) member.

    Excludes transmission carriers - those are `_branch_side`'s to count,
    unsigned, once per member.
    """
    one_port = one_port_contributions(sql, carrier_of_bus, resolved, nyears)
    branch = branch_contributions(sql, ports, resolved)
    combined = pd.concat([one_port, branch], ignore_index=True)
    if combined.empty:
        return pd.DataFrame(columns=["bus", "carrier", "value"])

    active = combined["active"].astype(bool)
    excluded = combined["carrier"].isin(transmission_carriers)
    kept = combined[active & ~excluded].copy()
    kept["carrier"] = kept["carrier"].fillna(value="")
    if kept.empty:
        return pd.DataFrame(columns=["bus", "carrier", "value"])

    if metric == "expanded":
        gated = expanded_gate(kept)
        return gated.rename(columns={"expanded": "value"})

    column = {"installed": "value", "optimal": "opt_value", "capex": "capex"}[metric]
    return (
        kept.groupby(["bus", "carrier"], dropna=False)[column]
        .sum()
        .reset_index()
        .rename(columns={column: "value"})
    )


def _branch_side(
    ports: pd.DataFrame, member_ports: pd.DataFrame, resolved: str, metric: _Metric
) -> pd.DataFrame:
    """Transmission contributions, one row per member: its own carrier, unsigned.

    Attributed to its first port's bus (mirroring `at_port="bus0"`), so the
    grand total is the same whether the caller groups by bus or by carrier -
    except for the exotic case of a multi-port member whose first port isn't
    even on `resolved` (it counts as transmission on `x_ports` alone, two or
    more of its *other* ports on `resolved`). pypsa's own reference
    (`n.statistics.*(at_port="bus0", bus_carrier=resolved, ...)`) reads a
    `NaN` for such a port and drops it entirely; dropped here the same way,
    rather than attributed to a bus of the wrong carrier.
    """
    active = member_ports["active"].astype(bool)
    transmission = member_ports[(member_ports["x_ports"] > 1) & active].copy()
    if transmission.empty:
        return pd.DataFrame(columns=["bus", "carrier", "value"])

    first_ports = ports[ports["port"] == 0][
        ["component", "name", "bus", "bus_carrier", "capex"]
    ]
    transmission = transmission.merge(first_ports, on=["component", "name"], how="left")
    transmission = transmission[transmission["bus_carrier"] == resolved]
    if transmission.empty:
        return pd.DataFrame(columns=["bus", "carrier", "value"])

    if metric == "installed":
        value = transmission["nom"]
    elif metric == "optimal":
        value = transmission["nom_opt"]
    elif metric == "capex":
        value = transmission["capex"]
    else:
        exceeds = transmission["nom_opt"].abs() > transmission["nom"].abs()
        value = (transmission["nom_opt"] - transmission["nom"]).where(exceeds, 0.0)

    return pd.DataFrame(
        {
            "bus": transmission["bus"],
            "carrier": transmission["own_carrier"].fillna(value=""),
            "value": value,
        }
    )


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
    _subtitle = "Annualised, unit snapshot weights"
