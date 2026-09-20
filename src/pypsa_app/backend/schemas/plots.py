"""Plot registry schemas: discovery, render request/response."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.plots.base import ChartType


class PlotParamFieldInfo(BaseModel):
    """One `params_model` field, as the client needs to build a control for it."""

    name: str
    type: Literal["string", "number", "boolean", "enum"]
    default: Any = None
    required: bool
    role: Literal["bus_carrier", "component", "source", "step", "chart"] | None = None
    choices: list[str] | None = None


class PlotFrameDefaults(BaseModel):
    """A kind's own wording for the frame it renders, before any client override."""

    title: str
    subtitle: str | None = None
    unit: str | None = None


class PlotKindInfo(BaseModel):
    """One registered kind, as `GET /plots/kinds` lists it."""

    name: str
    title: str
    needs_results: bool
    chart_types: list[ChartType]
    default_chart: ChartType
    params: list[PlotParamFieldInfo]
    frame_defaults: PlotFrameDefaults


class PlotKindsResponse(BaseModel):
    kinds: list[PlotKindInfo]


class PlotRenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    network_id: UUID
    params: dict[str, Any] = Field(default_factory=dict)


class PlotFramePayload(BaseModel):
    columns: list[str]
    rows: list[list[float | str | None]]


class PlotRenderResponse(BaseModel):
    kind: str
    network_id: UUID
    chart: ChartType
    params: dict[str, Any]
    option: dict[str, Any]
    frame: PlotFramePayload
    frame_defaults: PlotFrameDefaults
