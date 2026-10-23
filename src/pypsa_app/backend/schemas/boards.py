"""Board schemas: the chart ledger a project's networks offer, the Results
board that holds the charts drawn for one network, and the agent's request to
put a ledger row on it (lkslab/pypsa-app#495)."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic reads it at runtime
from typing import Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic reads it at runtime

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001

__all__ = [
    "BoardEntry",
    "BoardSentResponse",
    "ChartOrigin",
    "LedgerNetwork",
    "LedgerPlot",
    "LedgerRow",
    "SeenRequest",
    "ShowPlotItem",
    "ShowPlotsResult",
    "ShownEntry",
]

ChartOrigin = Literal["seeded", "asked", "ranked", "adjusted"]


class LedgerNetwork(BaseModel):
    """The network a ledger row draws: the listing's identity for it."""

    model_config = ConfigDict(frozen=True)

    path: str
    name: str
    run_id: UUID | None = None
    origin: Literal["converted", "upload", "workflow"]
    solved: bool
    horizon: int | None = None


class LedgerPlot(BaseModel):
    """The catalogue plot a ledger row stands for."""

    model_config = ConfigDict(frozen=True)

    slug: str
    number: int
    name: str
    role: str


class LedgerRow(BaseModel):
    """One (network, catalogue plot) pair: drawable with `definition`, or not,
    with the catalogue's reason. `row_id` is `<network path>#<plot slug>`."""

    model_config = ConfigDict(frozen=True)

    row_id: str
    network: LedgerNetwork
    plot: LedgerPlot
    available: bool
    reason: str | None = None
    definition: ChartDefinition | None = None
    record_version: str


class BoardEntry(BaseModel):
    """One chart on a network's Results board."""

    id: UUID
    project_id: UUID
    network_path: str
    position: int
    definition: ChartDefinition
    fingerprint: str
    slug: str | None = None
    title: str
    gist: str
    origin: ChartOrigin
    message_id: UUID | None = None
    record_version_drawn: str
    sent_to_report_at: datetime | None = None
    created_at: datetime
    directive: str


class ShowPlotItem(BaseModel):
    """One plot the agent puts on a board: a ledger row, optionally with
    changed parameters, optionally replacing an entry it adjusts."""

    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(description="A ledger row id, `<network path>#<plot slug>`.")
    query: dict[str, Any] | None = Field(
        default=None,
        description="Parameter overrides merged into the plot's query; the "
        "source, form, networks and facet stay the catalogue's.",
    )
    replace_entry_id: UUID | None = Field(
        default=None,
        description="The board entry this plot replaces, for an adjusted "
        "version of a chart already shown.",
    )


class BoardSentResponse(BaseModel):
    """A "Send to project report" receipt: the report and the stamp."""

    report_id: UUID
    sent_to_report_at: datetime


class ShownEntry(BaseModel):
    """One board entry the agent's `show_plots` put up, as the chat card needs it."""

    entry_id: UUID
    network_path: str
    slug: str | None = None
    title: str
    gist: str


class ShowPlotsResult(BaseModel):
    """What `show_plots` answers the model with."""

    project_id: UUID
    entries: list[ShownEntry]


OutcomeKind = Literal["viewed", "opened_from_chat", "sent", "adjusted"]


class SeenRequest(BaseModel):
    """What the user did with a board entry the ranker fired."""

    kind: OutcomeKind
