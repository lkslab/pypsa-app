"""Custom figure bundle schemas: what the project route and the agent's
project-figure back channel serve for a `.pypsa-app/figures/<id>/` bundle."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class FigureNetworkRef(BaseModel):
    """A network a figure cites by record path, `missing` once its record is gone."""

    path: str
    missing: bool


class FigureMetaResponse(BaseModel):
    """A bundle's `meta.json`, as served back to a client."""

    title: str
    subtitle: str | None = None
    caption: str | None = None
    source: str | None = None
    networks: list[FigureNetworkRef] | Literal["custom"]
    session_id: UUID | None = None
    anchor: str | None = None
    kind: str | None = None
    # False for an app-drawn chart with no script: the Regenerate pill
    # stays disabled and the regenerate routes refuse it.
    regenerable: bool = True
    created_at: datetime
    updated_at: datetime


class FigureListItemResponse(FigureMetaResponse):
    """One bundle in a project's figure list: its meta plus the id it's
    addressed by."""

    figure_id: str


class AgentFigureBundleCreate(BaseModel):
    """The `meta` multipart field's JSON content. `file` (figure.json) and
    `script` arrive as their own separate multipart parts -- see the route."""

    title: str = Field(min_length=1, max_length=255)
    subtitle: str | None = Field(default=None, max_length=255)
    caption: str | None = Field(default=None, max_length=2000)
    source: str | None = Field(default=None, max_length=2000)
    networks: list[str] = Field(default_factory=list)
    # The chart's name label (an analyst's anchor), when it was drawn under one.
    anchor: str | None = Field(default=None, max_length=255)
    kind: str | None = Field(default=None, max_length=64)


class AgentFigureBundleResponse(BaseModel):
    """A bundle as the agent's tools get it back: the id, the project it
    lives in, its title and the `::figure{...}` line that embeds it."""

    figure_id: str
    project_id: UUID
    title: str
    directive: str


class AgentFigureBundleListed(AgentFigureBundleResponse):
    """One of a session's bundles, as the session lists them: the
    anchor it was drawn under is how the writer matches it to a slot."""

    caption: str | None = None
    anchor: str | None = None
    kind: str | None = None


class AgentFigureBundleDetail(BaseModel):
    figure_id: str
    script: str
    meta: FigureMetaResponse
