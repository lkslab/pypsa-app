"""The statistics vocabulary the agent tool, chart recipes and engine share.

`StatisticsParams` is a metric and the options pypsa's `n.statistics` takes for
it, without the networks to compute it over. Plain pydantic, so the agent and
the app read one schema. Cross-field refusals (an option the metric does not
take) live with the engine, not here.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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

MAX_NETWORKS = 8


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


class StatisticsParams(BaseModel):
    """A metric and its options, over whichever networks the caller names."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric = Field(description="The statistic to compute.")
    groupby: list[str] | Literal[False] | None = Field(
        default=None,
        description=(
            "Grouping columns from bus, bus_carrier, carrier, country, location, "
            "name, unit. Omit for the metric's default (usually carrier); false "
            "keeps every asset."
        ),
    )
    filters: StatisticsFilters = Field(
        default_factory=StatisticsFilters,
        description="Which assets to count: carrier, bus_carrier, at_port, components.",
    )
    groupby_time: Literal["sum", "mean", "none"] | None = Field(
        default=None,
        description='Time aggregation; "none" keeps one row per snapshot.',
    )
    step: Literal["M", "W", "D", "snapshot"] | None = Field(
        default=None, description="Time resolution of the result."
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict a time metric to a snapshot range."
    )
    drop_zero: bool = Field(default=True, description="Drop all-zero rows.")
    storage: bool = Field(
        default=False, description="Capacity metrics only: count storage units."
    )
    cost_types: list[CostType] | None = Field(
        default=None, description="opex and system_cost only: cost types to count."
    )
    direction: Literal["supply", "withdrawal", "both", "input", "output"] | None = (
        Field(
            default=None,
            description=(
                "energy_balance: supply, withdrawal or both; "
                "revenue: input, output or both."
            ),
        )
    )
    weighting: Literal["load", "time"] = Field(
        default="load",
        description=(
            "prices only: weight by load or by time. Leave unset unless metric "
            'is "prices"; any other metric refuses an explicit value.'
        ),
    )
