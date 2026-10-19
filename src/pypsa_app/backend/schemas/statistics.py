"""The statistics response, one tidy table."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from recordstats.vocabulary import MAX_NETWORKS, StatisticsParams

MAX_BATCH_SPECS = 30
# Networks one agent statistics call may span; the analyst reads one at a time.
MAX_AGENT_STATISTICS_NETWORKS = 4


class StatisticsResponse(BaseModel):
    """A statistic as columns of equal length.

    `dimensions` names the leading columns, `value` is the last. Snapshots
    and steps are ISO strings, and a NaN or infinite value is null.
    """

    metric: str
    unit: str | None
    dimensions: list[str]
    columns: dict[str, list[str | float | int | None]]


class AgentStatisticsResponse(StatisticsResponse):
    """The statistics response for the agent: the first rows and the full count."""

    total_rows: int


class AgentStatisticsRequest(BaseModel):
    """The agent's statistics body: the turn's project is the credential's."""

    model_config = ConfigDict(extra="forbid")

    networks: list[str] = Field(min_length=1, max_length=MAX_NETWORKS)
    query: StatisticsParams


class StatisticsRequest(BaseModel):
    """The `networks` record paths in the project's workdir, and the query over them."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    networks: list[str] = Field(min_length=1, max_length=MAX_NETWORKS)
    query: StatisticsParams
