"""Request and result shapes of the agent's per-network statistics batch."""

from typing import Any

from pydantic import BaseModel, Field

from pypsa_app.backend.utils.allowlists import StatisticName

MAX_BATCH_SPECS = 30
# Networks one agent statistics call may span; the analyst reads one at a time.
MAX_AGENT_STATISTICS_NETWORKS = 4


class StatisticsParams(BaseModel):
    """Request for statistics data

    For single network: Maps to Network.statistics.<statistic>(<parameters>)
    For multiple networks:
        Maps to NetworkCollection.statistics.<statistic>(<parameters>)
    """

    network_ids: list[str] = Field(
        ..., min_length=1, description="List of network UUIDs (single or multiple)"
    )
    statistic: StatisticName = Field(..., description="Statistics method to call")
    parameters: dict[str, Any] = Field(
        default_factory=dict, description="Parameters for the statistics method"
    )


class StatisticSpec(BaseModel):
    """One statistic in a batch, tagged with the key its result comes back under."""

    key: str = Field(..., description="Caller's id for this spec")
    statistic: StatisticName
    parameters: dict[str, Any] = Field(default_factory=dict)


class BatchStatisticsParams(BaseModel):
    """Several statistics over one load of the same networks."""

    network_ids: list[str] = Field(..., min_length=1)
    specs: list[StatisticSpec] = Field(..., min_length=1, max_length=MAX_BATCH_SPECS)
