"""Board schemas: the chart ledger a project offers, the boards that hold the
charts drawn for one scope, and the agent's request to put a ledger row on
one (lkslab/pypsa-app#495, #496).

A scope is what a board belongs to: a network record (its Results section),
a run, or the planned run of a study session (their Inputs section), or a
run's set of scenario networks (its Compare section)."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic reads it at runtime
from typing import Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic reads it at runtime

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001

__all__ = [
    "BoardEntry",
    "BoardScope",
    "BoardSentResponse",
    "ChartOrigin",
    "LedgerNetwork",
    "LedgerPlot",
    "LedgerRow",
    "LedgerScope",
    "PlannedRun",
    "PlotFamily",
    "ScopeKind",
    "SeenRequest",
    "ShowPlotItem",
    "ShowPlotsResult",
    "ShownEntry",
]

ChartOrigin = Literal["seeded", "asked", "ranked", "adjusted"]
ScopeKind = Literal["network", "run", "planned", "compare"]
PlotFamily = Literal["results", "inputs", "compare"]


class BoardScope(BaseModel):
    """What a board belongs to: a network by its record path, a run by its
    id (its Inputs, or with `compare` its scenarios side by side), a study
    session's planned run by the session id."""

    model_config = ConfigDict(frozen=True)

    kind: ScopeKind
    id: str


class LedgerScope(BoardScope):
    """A ledger row's scope, named for the reader; an input row also carries
    the countries its map frames and the weather cutout it reads."""

    name: str
    countries: list[str] | None = None
    cutout: str | None = None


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
    family: PlotFamily = "results"


class LedgerRow(BaseModel):
    """One (scope, catalogue plot) pair: drawable with `definition`, or not,
    with the reason. `row_id` is `<network path>#<plot slug>` for a results
    plot, `inputs/<scope kind>/<scope id>#<plot slug>` for an input plot and
    `compare/<run id>#<plot slug>` for a comparison of a run's scenarios.
    `version` is what the chart draws from: the record version, the dataset
    version of an input plot, or a digest of a comparison's record versions."""

    model_config = ConfigDict(frozen=True)

    row_id: str
    scope: LedgerScope
    network: LedgerNetwork | None = None
    plot: LedgerPlot
    available: bool
    reason: str | None = None
    definition: ChartDefinition | None = None
    version: str


class BoardEntry(BaseModel):
    """One chart on a board."""

    id: UUID
    project_id: UUID
    scope_kind: ScopeKind
    scope_id: str
    position: int
    definition: ChartDefinition
    fingerprint: str
    slug: str | None = None
    title: str
    gist: str
    origin: ChartOrigin
    message_id: UUID | None = None
    version_drawn: str
    sent_to_report_at: datetime | None = None
    created_at: datetime
    directive: str


class ShowPlotItem(BaseModel):
    """One plot the agent puts on a board: a ledger row, optionally with
    changed parameters, optionally replacing an entry it adjusts."""

    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(
        description="A ledger row id: `<network path>#<plot slug>` for a "
        "results plot, `inputs/<run|planned>/<id>#<plot slug>` for an input "
        "plot, `compare/<run id>#<plot slug>` for a comparison of a run's "
        "scenarios."
    )
    query: dict[str, Any] | None = Field(
        default=None,
        description="Parameter overrides merged into the plot's query; the "
        "source, form, networks and facet stay the catalogue's.",
    )
    networks: list[str] | None = Field(
        default=None,
        min_length=2,
        max_length=12,
        description="Comparison rows only: the network paths to compare "
        "instead of the run's scenarios, in order, the first the reference "
        "unless the query names another; any of the project's ready networks.",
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
    scope_kind: ScopeKind
    scope_id: str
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


class PlannedRun(BaseModel):
    """A study session's run before it is submitted: what the Runs list shows
    while the study scopes, with the countries its maps frame."""

    session_id: UUID
    name: str
    stage: Literal["scoping", "pre-bundle", "post-oracle"]
    countries: list[str] | None = None
    """The settled countries, None while unsettled or when all of them."""
    created_at: datetime
