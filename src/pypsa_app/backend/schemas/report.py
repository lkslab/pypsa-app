"""Report schemas: the block model, and the CRUD envelopes around it.

A report is a document: sections of blocks, each block a fraction of a row wide. Blocks
are a discriminated union so the union reaches OpenAPI and the frontend gets
typed blocks instead of an untyped bag, and so an unknown ``type`` is rejected
at the boundary rather than crashing a renderer later.
"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.utils.allowlists import StatisticName, VizType

BlockWidth = Annotated[float, Field(gt=0, le=1)]


class ChartBlock(BaseModel):
    """A statistic drawn as a chart. The engine is chosen from ``viz``, not here."""

    type: Literal["chart"]
    id: str
    title: str = ""
    statistic: StatisticName
    viz: VizType
    parameters: dict[str, Any] = Field(default_factory=dict)
    width: BlockWidth = 1.0


class KpiBlock(BaseModel):
    """One number, aggregated client-side from a statistic."""

    type: Literal["kpi"]
    id: str
    title: str
    statistic: StatisticName
    parameters: dict[str, Any] = Field(default_factory=dict)
    agg: Literal["sum", "mean", "max", "min"] = "sum"
    unit: str = ""
    width: BlockWidth = 1.0


class TextBlock(BaseModel):
    """Narration between the charts."""

    type: Literal["text"]
    id: str
    text: str = ""
    width: BlockWidth = 1.0


Block = Annotated[ChartBlock | KpiBlock | TextBlock, Field(discriminator="type")]


class Section(BaseModel):
    id: str
    title: str
    blocks: list[Block] = Field(default_factory=list)


class ReportContent(BaseModel):
    """The whole document."""

    sections: list[Section] = Field(default_factory=list)


class ReportResponse(BaseModel):
    id: UUID
    name: str
    owner: UserPublicResponse
    network_ids: list[UUID]
    content: ReportContent
    project_id: UUID | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReportCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    # Required. A report is an artifact of a project, never loose.
    project_id: UUID
    # Empty is allowed: a report can be authored before it has a network.
    network_ids: list[UUID] = Field(default_factory=list)
    # None asks the server for the default template.
    content: ReportContent | None = None


class ReportUpdate(BaseModel):
    """A save, carrying the updated_at it was based on as a concurrency token."""

    updated_at: datetime
    name: str | None = None
    content: ReportContent | None = None
    # None leaves the attachments alone, a list replaces them in that order.
    network_ids: list[UUID] | None = None
    # Omitted leaves the project alone, an id moves the report.
    project_id: UUID | None = None

    @model_validator(mode="after")
    def _reject_detach(self) -> "ReportUpdate":
        """A report moves between projects, it never leaves all of them."""
        if "project_id" in self.model_fields_set and self.project_id is None:
            msg = "project_id cannot be null"
            raise ValueError(msg)
        return self
