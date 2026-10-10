"""The one query model every statistics consumer passes, and its validation.

A `StatisticsQuery` names a metric, the networks to compute it over and the
options pypsa's `n.statistics` takes for that metric. `StatisticsFrame` is
the tidy answer. Validation refuses an option the metric does not take, so a
silently ignored `storage=True` never reaches the engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 - pydantic resolves it at runtime
from typing import TYPE_CHECKING, Literal, Self
from uuid import UUID  # noqa: TC003 - pydantic resolves it at runtime

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.statistics.groupers import known_groupers

if TYPE_CHECKING:
    import pandas as pd

Metric = Literal[
    "system_cost",
    "capex",
    "installed_capex",
    "expanded_capex",
    "overnight_cost",
    "fom",
    "optimal_capacity",
    "installed_capacity",
    "expanded_capacity",
    "opex",
    "supply",
    "withdrawal",
    "transmission",
    "energy_balance",
    "curtailment",
    "capacity_factor",
    "revenue",
    "market_value",
    "prices",
]

CostType = Literal[
    "marginal_cost",
    "marginal_cost_quadratic",
    "marginal_cost_storage",
    "spill_cost",
    "start_up_cost",
    "shut_down_cost",
    "stand_by_cost",
]

# pypsa's default component set, `sorted(branch | one_port)`.
COMPONENTS: tuple[str, ...] = (
    "Generator",
    "Line",
    "Link",
    "Load",
    "Process",
    "ShuntImpedance",
    "StorageUnit",
    "Store",
    "Transformer",
)

# Metrics computed once over the whole horizon, with no time axis to aggregate.
STATIC_METRICS: frozenset[str] = frozenset(
    {
        "capex",
        "installed_capex",
        "expanded_capex",
        "overnight_cost",
        "fom",
        "optimal_capacity",
        "installed_capacity",
        "expanded_capacity",
    }
)

CAPACITY_METRICS: frozenset[str] = frozenset(
    {"optimal_capacity", "installed_capacity", "expanded_capacity"}
)

# Metrics taking each of the metric-specific options, and the values they accept.
_COST_TYPE_METRICS = frozenset({"opex", "system_cost"})
_DIRECTIONS: dict[str, frozenset[str]] = {
    "energy_balance": frozenset({"supply", "withdrawal", "both"}),
    "revenue": frozenset({"input", "output", "both"}),
}

MAX_NETWORKS = 8


class StatisticsQueryError(DomainError):
    """A statistics query the engine refuses, naming the offending field."""

    status_code = 422


class StatisticsFilters(BaseModel):
    """Which assets a statistic counts."""

    model_config = ConfigDict(extra="forbid")

    carrier: str | list[str] | None = None
    bus_carrier: str | list[str] | None = None
    at_port: int | list[int] | Literal["all"] | None = None
    components: list[str] | None = None


class SnapshotWindow(BaseModel):
    """A snapshot range to restrict a time metric to.

    An app extension on top of pypsa's statistics, so it is not parity-gated.
    """

    model_config = ConfigDict(extra="forbid")

    start: datetime | None = None
    end: datetime | None = None


class StatisticsQuery(BaseModel):
    """One statistics request: a metric over one or several networks."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric
    networks: list[str] = Field(min_length=1, max_length=MAX_NETWORKS)
    groupby: list[str] | Literal[False] | None = None
    filters: StatisticsFilters = Field(default_factory=StatisticsFilters)
    groupby_time: Literal["sum", "mean", "none"] | None = None
    step: Literal["M", "W", "D", "snapshot"] | None = None
    window: SnapshotWindow | None = None
    drop_zero: bool = True
    storage: bool = False
    cost_types: list[CostType] | None = None
    direction: Literal["supply", "withdrawal", "both", "input", "output"] | None = None
    weighting: Literal["load", "time"] = "load"

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_options(self)
        return self


class StatisticsRequest(StatisticsQuery):
    """`StatisticsQuery` as the HTTP surfaces take it: `networks` are record
    paths inside the workdir of `project_id`."""

    project_id: UUID


def parse_query(payload: object) -> StatisticsQuery:
    """`payload` as a `StatisticsQuery`, schema errors as `StatisticsQueryError`."""
    try:
        return StatisticsQuery.model_validate(payload)
    except ValidationError as exc:
        raise StatisticsQueryError(_describe(exc)) from exc


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or 'query'}: {err['msg']}"
        for err in exc.errors()
    )


def _refuse(field: str, reason: str) -> None:
    msg = f"{field}: {reason}"
    raise StatisticsQueryError(msg)


def _check_options(query: StatisticsQuery) -> None:
    metric = query.metric
    if len(set(query.networks)) != len(query.networks):
        _refuse("networks", "each network may be listed once")
    if query.storage and metric not in CAPACITY_METRICS:
        _refuse("storage", f"is not an option of {metric}")
    if query.cost_types is not None and metric not in _COST_TYPE_METRICS:
        _refuse("cost_types", f"is not an option of {metric}")
    if query.direction is not None:
        allowed = _DIRECTIONS.get(metric)
        if allowed is None:
            _refuse("direction", f"is not an option of {metric}")
        elif query.direction not in allowed:
            _refuse(
                "direction",
                f"{query.direction!r} is not a direction of {metric}, "
                f"use one of {sorted(allowed)}",
            )
    if "weighting" in query.model_fields_set and metric != "prices":
        _refuse("weighting", f"is not an option of {metric}")
    for field in _time_options_refused(metric):
        if getattr(query, field) is not None:
            _refuse(field, f"is not an option of {metric}, which has no time axis")
    if metric == "prices":
        _check_prices(query)
    if query.step is not None and query.groupby_time == "none":
        _refuse("step", 'cannot be combined with groupby_time="none"')
    _check_at_port(query.filters.at_port)
    _check_groupby(query.groupby)
    _check_components(query.filters.components)


def _check_at_port(at_port: int | list[int] | Literal["all"] | None) -> None:
    """Refuse a negative port: pypsa reads it as counting from the last port."""
    ports = [at_port] if isinstance(at_port, int) else at_port
    if isinstance(ports, list) and any(p < 0 for p in ports):
        _refuse("filters.at_port", "must be a port index of 0 or more")


# What pypsa's `prices` groups buses by: a Bus column (`bus_carrier` is its
# `carrier`), or the bus name. Anything else it refuses.
PRICE_GROUPERS: frozenset[str] = frozenset(
    {"name", "bus_carrier", "carrier", "country", "location", "unit"}
)


def _check_prices(query: StatisticsQuery) -> None:
    """`prices` is per bus: no asset filters, no sum over time."""
    for field in ("carrier", "at_port", "components"):
        if getattr(query.filters, field) is not None:
            _refuse(f"filters.{field}", "is not an option of prices, which is per bus")
    if query.groupby_time == "sum":
        _refuse("groupby_time", 'prices are averaged, use "mean" or "none"')
    if (
        query.groupby_time == "none"
        and isinstance(query.groupby, list)
        and query.groupby != ["name"]
    ):
        _refuse(
            "groupby",
            "pypsa's per-bus price series is not aggregated, so it cannot "
            'be grouped with groupby_time="none"',
        )
    if isinstance(query.groupby, list):
        for name in query.groupby:
            if name not in PRICE_GROUPERS and name in known_groupers():
                _refuse(
                    "groupby",
                    f"{name!r} cannot group prices, "
                    f"use one of {sorted(PRICE_GROUPERS)}",
                )


def _time_options_refused(metric: str) -> tuple[str, ...]:
    """The time options `metric` takes none of: a static metric has no time axis."""
    if metric in STATIC_METRICS:
        return ("groupby_time", "step", "window")
    return ()


def _check_groupby(groupby: list[str] | Literal[False] | None) -> None:
    if groupby is None or groupby is False:
        return
    if not groupby:
        _refuse("groupby", "names no grouper, pass false to keep every asset")
    known = known_groupers()
    for name in groupby:
        if name not in known:
            _refuse("groupby", f"unknown grouper {name!r}, known groupers: {known}")


def _check_components(components: list[str] | None) -> None:
    for name in components or ():
        if name not in COMPONENTS:
            _refuse("filters.components", f"unknown component {name!r}")


@dataclass(frozen=True)
class StatisticsFrame:
    """A statistic as a tidy frame: one column per dimension, then `value`.

    Values are raw ids and unrounded. `unit` is `None` when it is not one
    thing (energy over buses of several units).
    """

    frame: pd.DataFrame
    unit: str | None
    dimensions: tuple[str, ...]


__all__ = [
    "CAPACITY_METRICS",
    "COMPONENTS",
    "STATIC_METRICS",
    "CostType",
    "Metric",
    "SnapshotWindow",
    "StatisticsFilters",
    "StatisticsFrame",
    "StatisticsQuery",
    "StatisticsQueryError",
    "StatisticsRequest",
    "parse_query",
]
