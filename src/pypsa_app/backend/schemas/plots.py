"""Plot registry schemas: discovery, render request/response."""

from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.services.plots.base import ChartType

MAX_BATCH_SPECS = 30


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
    project_id: UUID
    network: str
    params: dict[str, Any] = Field(default_factory=dict)


class PlotFramePayload(BaseModel):
    columns: list[str]
    rows: list[list[float | str | None]]


class PlotRender(BaseModel):
    """One rendered chart: the shape a batch item carries."""

    kind: str
    network: str
    chart: ChartType
    params: dict[str, Any]
    option: dict[str, Any]
    frame: PlotFramePayload
    frame_defaults: PlotFrameDefaults


class PlotRenderResponse(PlotRender):
    """`PlotRender` plus the `::plot{...}` directive text a caller can quote
    back into a chat message or a report."""

    directive: str


class PlotBatchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    kind: str
    network: str
    params: dict[str, Any] = Field(default_factory=dict)


class PlotBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    specs: list[PlotBatchSpec] = Field(min_length=1, max_length=MAX_BATCH_SPECS)

    @model_validator(mode="after")
    def _keys_are_unique(self) -> Self:
        keys = [spec.key for spec in self.specs]
        if len(set(keys)) != len(keys):
            msg = "Duplicate keys in batch request"
            raise ValueError(msg)
        return self


class PlotBatchError(BaseModel):
    status: int
    detail: str


class PlotBatchItem(BaseModel):
    ok: PlotRender | None = None
    error: PlotBatchError | None = None


class PlotBatchResponse(BaseModel):
    results: dict[str, PlotBatchItem]
