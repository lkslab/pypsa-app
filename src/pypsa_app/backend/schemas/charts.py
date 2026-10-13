"""Chart schemas: the stored recipe call and its rendered spec."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.charts.registry import ChartSourceInfo
from pypsa_app.backend.services.charts.spec import ChartSpec

__all__ = [
    "AgentChartResponse",
    "ChartCreate",
    "ChartLint",
    "ChartListItem",
    "ChartNetwork",
    "ChartResponse",
    "ChartSourceInfo",
]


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


class ChartCreate(BaseModel):
    recipe: str = Field(..., min_length=1, max_length=64)
    networks: list[str] = Field(..., min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class ChartListItem(BaseModel):
    id: UUID
    project_id: UUID
    recipe: str
    params: dict[str, Any]
    network_ids: list[str]
    meta: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ChartResponse(BaseModel):
    id: UUID
    project_id: UUID
    recipe: str
    params: dict[str, Any]
    network_ids: list[str]
    meta: dict[str, Any]
    networks: list[ChartNetwork]
    spec: ChartSpec


class AgentChartResponse(BaseModel):
    """What the agent's chart tool gets back: the directive to paste, never the spec."""

    chart_id: UUID
    directive: str
    title: str
    lint: ChartLint | None
