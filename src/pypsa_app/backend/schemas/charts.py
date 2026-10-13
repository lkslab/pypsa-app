"""Chart schemas: the render request and its response."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.charts.definition import ChartDefinition
from pypsa_app.backend.services.charts.spec import ChartSpec

__all__ = [
    "ChartLint",
    "ChartNetwork",
    "ChartRenderRequest",
    "ChartRenderResponse",
]


class ChartRenderRequest(BaseModel):
    """A chart to draw: the flat `{source, form, query, networks}` plus the project.

    `networks` are record paths in the project's workdir. The source-aware
    service validates `form` and `query`, so an unknown source lists the known
    ones.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    source: str = Field(..., min_length=1, max_length=64)
    form: str | None = None
    query: dict[str, Any] = Field(default_factory=dict)
    networks: list[str]


class ChartNetwork(BaseModel):
    """One network a chart draws: its record path and display name."""

    id: str
    name: str


class ChartLint(BaseModel):
    """What a generic chart would draw, so the agent can check before citing it."""

    x: str | None
    series: str | None
    series_count: int
    points: int
    unit: str | None
    notes: list[str]


class ChartRenderResponse(BaseModel):
    """A rendered chart: the canonical definition, its spec and the directive."""

    definition: ChartDefinition
    spec: ChartSpec
    networks: list[ChartNetwork]
    title: str
    directive: str
    lint: ChartLint
