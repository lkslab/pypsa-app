"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from agent.contract import agent_options
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, RunStatus
from pypsa_app.backend.referee.bundle import ModelName
from pypsa_app.backend.referee.verdict import Finding, Stage, Verdict
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.figures import AgentFigureBundleResponse
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.statistics import (
    MAX_AGENT_STATISTICS_NETWORKS,
    MAX_BATCH_SPECS,
)
from pypsa_app.backend.services.networks.sql import QUERY_SQL_MAX_CHARS
from pypsa_app.backend.services.refs import network_ref, run_ref
from pypsa_app.backend.utils.allowlists import StatisticName


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    # Set on a call a nested agent made: the subagent's name and the id of
    # the outer call that dispatched it. Null on the outer agent's own calls.
    agent: str | None = None
    parent_id: str | None = None


class ToolCallDetail(BaseModel):
    """One stored tool call with the whole return the model read.

    The message list carries a call's 200-character preview only; this is
    what the Context tab shows when a reader expands the call. `result` is
    the return as the tool produced it (a string, or JSON data), null on a
    call whose turn ended before it returned.
    """

    id: str
    message_id: UUID
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    agent: str | None = None
    parent_id: str | None = None
    result: Any | None = None


class ReportRefPart(BaseModel):
    """The link to the session's Findings report a turn updated, one per
    report however many blocks it added."""

    type: Literal["report-ref"]
    report_id: UUID
    name: str


class RunRefPart(BaseModel):
    type: Literal["run-ref"]
    run_id: UUID
    name: str


# A settled monitor's outcome, collapsed onto one status a chip renders
# without reading the model-facing outcome text.
MonitorOutcomeStatus = Literal["finished", "failed", "timed_out", "cancelled"]


class TaskRefPart(BaseModel):
    """A watched background task's settled outcome, as the parent session
    sees it, replayed as a chip instead of the model's own text."""

    type: Literal["task-ref"]
    task_id: UUID
    name: str
    status: MonitorOutcomeStatus
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class ChangedFileEntry(BaseModel):
    """One touched file in a change card. Counts are null for binary files."""

    path: str
    status: str
    additions: int | None
    deletions: int | None


class ChangeCardPart(BaseModel):
    """The files a turn changed in the workflow tree, with the two tree SHAs."""

    type: Literal["change-card"]
    files: list[ChangedFileEntry]
    from_tree: str
    to_tree: str


class FigurePart(BaseModel):
    """A figure a turn stored under the session, rendered inline in chat."""

    type: Literal["figure"]
    figure_id: str
    name: str
    caption: str = ""
    media_type: str


class PlotPart(BaseModel):
    """A deterministic chart a turn rendered, drawn by the report page's own
    plot component from the same registry the render came from."""

    type: Literal["plot"]
    kind: str
    network_id: UUID
    params: dict[str, Any] = Field(default_factory=dict)
    directive: str


class CustomFigurePart(BaseModel):
    """A custom figure bundle a turn created or regenerated, rendered inline
    in chat and reused from a report alike."""

    type: Literal["custom-figure"]
    figure_id: str
    project_id: UUID
    title: str
    directive: str


class SubagentInputPart(BaseModel):
    """The input a dispatch call handed to a subagent, replayed in the parent turn."""

    type: Literal["subagent-input"]
    input: dict[str, Any]


class SubagentOutputPart(BaseModel):
    """A subagent's own turn result, the phase 1 ``SubagentEnvelope`` shape
    (``output``, ``error``, ``requests``, ``input_tokens``, ``output_tokens``)."""

    type: Literal["output"]
    envelope: dict[str, Any]


class SubagentRefPart(BaseModel):
    """A dispatched subagent call as the parent session sees it, a link to
    the child session plus the envelope it resumed with.

    ``session_id`` and ``envelope`` are null when the settled outcome carries
    neither (an expired watch never learned the child session's outcome).
    """

    type: Literal["subagent-ref"]
    session_id: UUID | None
    name: str
    status: MonitorOutcomeStatus
    error: str | None
    envelope: dict[str, Any] | None
    started_at: datetime
    finished_at: datetime | None


MessagePart = Annotated[
    TextPart
    | ToolCallPart
    | ReportRefPart
    | RunRefPart
    | TaskRefPart
    | ChangeCardPart
    | FigurePart
    | PlotPart
    | CustomFigurePart
    | SubagentInputPart
    | SubagentOutputPart
    | SubagentRefPart,
    Field(discriminator="type"),
]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)
    # Why a turn ended in status "error", the one line the chat shows beside
    # Retry after a reload as well as live. Null otherwise.
    error: str | None = None


# "event" is a system-injected turn (e.g. a resume payload), fed to the model as user.
MessageRole = Literal["user", "assistant", "event"]
# "interrupted" is a turn stranded mid-stream by a process restart, settled on recovery.
MessageStatus = Literal["complete", "streaming", "error", "cancelled", "interrupted"]


class MonitorResponse(BaseModel):
    """One armed or settled watch over a run, Prefect task, or subagent."""

    id: UUID
    kind: Literal["run", "task", "subagent"]
    subject_id: UUID
    name: str
    state: Literal["armed", "fired", "expired", "cleared"]
    started_at: datetime
    # Null while armed, stamped once fired/expired/cleared. The client's own
    # one-minute polling backoff for a pending (settled, undelivered) monitor
    # is measured from here.
    settled_at: datetime | None = None
    # Set for a run-kind monitor, null for a task-kind one or a run-kind one
    # whose subject no longer exists (the outer join in active_monitors).
    run_status: RunStatus | None = None
    # Set for a subagent-kind monitor, the dispatched child session's id.
    child_session_id: UUID | None = None


class AgentMonitorArm(BaseModel):
    """Arm a watch over a run or task the caller did not itself start."""

    subject_id: UUID
    # Seconds. Left unset, a task gets its default deadline and a run none.
    timeout: int | None = Field(default=None, ge=1, le=7200)


class SubagentDispatchRequest(BaseModel):
    """A parent turn's dispatch call, relayed to the back channel to spawn
    the child session."""

    name: str = Field(min_length=1, max_length=255)
    input: dict[str, Any]
    call_id: str | None = Field(default=None, max_length=255)


class SubagentDispatchResponse(BaseModel):
    monitor_id: UUID
    session_id: UUID
    name: str
    status: Literal["dispatched"]


class AgentOptionResponse(BaseModel):
    """One primary agent the user can switch a session to, from
    ``agent.contract.AgentOption``."""

    name: str
    description: str
    default: bool

    model_config = ConfigDict(from_attributes=True)


class AgentSessionResponse(BaseModel):
    id: UUID
    name: str
    # Null means the instance default model.
    model: str | None
    project_id: UUID
    instructions: str | None = None
    active_agent: str | None = None
    study_type: str | None = None
    # Set only on a subagent's own child session.
    subagent_name: str | None = None
    parent_message_id: UUID | None = None
    parent_session_id: UUID | None = None
    # The session's Findings report: bound at creation (the report tab open
    # when the chat started), or created by the first finding added.
    report_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    # Set by the route, not the ORM, every currently armed or pending monitor
    # on this session. Kept separate from the ORM's own ``monitor_rows``
    # relationship (see its docstring) to avoid a lazy-load collision under
    # ``from_attributes``.
    monitors: list[MonitorResponse] = Field(default_factory=list)
    # Set by the route: the session's currently streaming assistant message,
    # if any. The only way a client finds a live turn to attach to besides
    # the immediate ``TurnStartedResponse.message_id`` from its own post --
    # the messages list itself is history only.
    live_message_id: UUID | None = None
    # The primary agents this session may be switched to from its current one
    # (`agent.switching.TRANSITIONS`); what the composer's slash menu offers.
    # Filled from ``active_agent`` on validation, so an ORM row and a
    # hand-built response agree.
    agent_options: list[AgentOptionResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _fill_agent_options(self) -> "AgentSessionResponse":
        if not self.agent_options:
            self.agent_options = [
                AgentOptionResponse.model_validate(option)
                for option in agent_options(self.active_agent)
            ]
        return self


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly.

    ``study_type`` is the landing tile the chat was opened from, validated
    against the registry (`is_known_study_type`) and fixed for the session's
    life: there is no field for it on ``AgentSessionUpdate``.

    A set ``report_id`` must name a report already in that project; it binds
    the new session to it so the session's Findings land there.
    """

    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID
    instructions: str | None = Field(default=None, max_length=64_000)
    study_type: str | None = Field(default=None, max_length=64)
    report_id: UUID | None = None


class AgentSessionUpdate(BaseModel):
    """Null model resets the session to the instance default.

    A session's project is fixed at creation, so there is no ``project_id``
    here. An omitted ``instructions`` leaves it alone, null clears it. A null
    ``name`` is a no-op; only a real value renames.
    """

    name: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=64_000)


class AgentActivate(BaseModel):
    """Switch the session to a primary agent, validated against the context
    tree (`is_known_agent`) and the switch table (`is_switch`), never a
    hardcoded set, so a future agent slots in without a schema change.
    """

    agent: str = Field(min_length=1, max_length=64)


class AgentActivateFromTurn(AgentActivate):
    """The model-proposed switch, with the closing playground's own summary
    for the handover note: what was covered, the toy models used, and the
    topic card the study should scope from."""

    concepts: list[str] = Field(default_factory=list, max_length=20)
    toy_models: list[str] = Field(default_factory=list, max_length=20)
    suggested_topic: str | None = Field(default=None, max_length=64)


class AgentActivatedResponse(BaseModel):
    active_agent: str
    # What the calling agent does with the rest of its reply, when the move
    # changes who answers next (the study's consultant starts right after).
    note: str | None = None


class AgentSessionAdminResponse(BaseModel):
    """One session as the admin listing sees it, identity and placement, no messages."""

    id: UUID
    name: str
    project_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentSessionListResponse(BaseModel):
    data: list[AgentSessionAdminResponse]
    meta: ListMeta


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    parts: AgentMessageParts
    status: MessageStatus
    created_at: datetime
    # Set when the row moved out of "streaming" into a terminal status. Null
    # for a row created already complete, where created_at suffices.
    completed_at: datetime | None = None
    # Null until the turn reports usage.
    input_tokens: int | None = None
    output_tokens: int | None = None
    # Null until the turn reports usage, or if the provider reported none.
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=32_000)


class TurnStartedResponse(BaseModel):
    message_id: UUID


class AgentRunCreate(BaseModel):
    configfile: str = Field(min_length=1, max_length=512)
    targets: list[str] | None = None
    snakemake_args: list[str] | None = None
    backend_id: UUID | None = None
    pull: list[str] | None = None


class AgentRunCreatedResponse(BaseModel):
    run_id: UUID
    # RunStatus serializes to its value since it is a StrEnum.
    status: str
    name: str
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentSharedResources(BaseModel):
    """The harness's `run.shared_resources` for a submission, with the
    sentence that explains it."""

    policy: Literal["base", False]
    exclude: list[str] = Field(default_factory=list)
    reason: str = ""
    # The scenario keys that forced per-scenario resources; empty when shared.
    unshared_keys: list[str] = Field(default_factory=list)


class AgentOverlayFile(BaseModel):
    """One file a submission stitches onto the checkout: a method payload's
    rule or script, or the bundle's own code, rule or data change."""

    # Workdir-relative.
    path: str
    # "added" when the pinned commit has no such file, "modified" when it
    # replaces one.
    mode: str
    # "methods/<id>/payload" or the bundle address of the change.
    origin: str


class AgentRunScenario(BaseModel):
    """One scenario of a bundle run's submission."""

    name: str
    # Workdir-relative, the network that exists on disk right now; null
    # until the scenario's compose or solve step has produced one.
    network_path: str | None = None
    # pass / fail once settled, null before.
    verdict: str | None = None


class AgentRunStatusResponse(BaseModel):
    run_id: UUID
    status: str
    kind: str
    exit_code: int | None = None
    jobs_finished: int | None = None
    total_job_count: int | None = None
    completed_at: datetime | None = None
    # The last log lines of a failed run, for the diagnostician; null otherwise.
    log_tail: str | None = None
    # A bundle run's submission: its model, index, every scenario with the
    # network it produced, the submission's verdict once settled and the
    # scenarios the workflow itself reported failed, for the results
    # analyst and the diagnostician; null / empty for any other run.
    model: str | None = None
    submission: int | None = None
    scenarios: list[AgentRunScenario] = Field(default_factory=list)
    verdict: str | None = None
    failed_scenarios: list[str] = Field(default_factory=list)
    # The run's configfile, workdir-relative, for a dry run of the same
    # config; a bundle run's scenarios file and sharing decision beside it.
    configfile: str | None = None
    scenarios_file: str | None = None
    shared_resources: AgentSharedResources | None = None
    # The files the submission stitched onto the checkout; empty for a
    # config-only submission and for any other run.
    overlay_files: list[AgentOverlayFile] = Field(default_factory=list)
    # Set only when a forced terminal fires, null for a run that ended
    # through its own natural report.
    status_reason: str | None = None
    # The first failure's exception line, null unless the run's `error` event fired.
    error: str | None = None
    # The run's earliest failed job, null for a run with no FAILED job row.
    failed_job: RunJobFailure | None = None
    # Every failed job, earliest first, with its exception and traceback,
    # capped in count and traceback size.
    failed_jobs: list[RunJobFailure] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentNetworkPromotedResponse(BaseModel):
    network_id: UUID
    name: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return network_ref(self.network_id)


class AgentNetworkSnapshots(BaseModel):
    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class AgentNetworkListed(BaseModel):
    """One project network as the agent and the landing block see it."""

    id: UUID
    name: str
    # Read off the record's output frames: optimised capacities or flows.
    solved: bool
    source_run_id: UUID | None = None
    snapshots: AgentNetworkSnapshots | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    record_missing: bool = False
    # The record's host path, the one deliberate path exposure in the
    # agent-facing surface: a sandboxed figure script needs it. None once the
    # record has gone from disk.
    record_path: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return network_ref(self.id)


class AgentStatisticSpec(BaseModel):
    """One statistic of a batch, keyed by the caller; `resample` a pandas rule.

    `drop` leaves the listed carriers' rows out; `groups` sums the rows into
    named groups by carrier, or, as `"use_sector"`, into the sector each
    carrier serves on the `bus_carrier` the parameters name (its consumers,
    with the fuel's own transport, storage and supply left out).
    """

    key: str = Field(min_length=1, max_length=64)
    statistic: StatisticName
    parameters: dict[str, Any] = Field(default_factory=dict)
    resample: str | None = Field(default=None, max_length=8)
    drop: list[str] | None = Field(default=None, max_length=200)
    groups: dict[str, list[str]] | Literal["use_sector"] | None = None


class AgentNetworkStatisticsRequest(BaseModel):
    network_ids: list[UUID] = Field(
        min_length=1, max_length=MAX_AGENT_STATISTICS_NETWORKS
    )
    specs: list[AgentStatisticSpec] = Field(min_length=1, max_length=MAX_BATCH_SPECS)


class AgentNetworkStatisticsResponse(BaseModel):
    """Per key, `{"ok": serialized frame}` or `{"error": what to change}`."""

    results: dict[str, dict[str, Any]]


NetworkFigureKind = Literal[
    "conversion_graph",
    "capacity_bars",
    "capacity_map",
    "energy_flows",
    "dispatch",
    "cost_treemap",
    "cost_bars",
]


class AgentNetworkFigureRequest(BaseModel):
    """One of the app's standard network figures, drawn from the record."""

    kind: NetworkFigureKind
    # The report anchor the chart is drawn under (net-capacity, fig-result, ...).
    name: str = Field(min_length=1, max_length=255)
    # The chart's own heading, what its frame shows.
    title: str = Field(min_length=1, max_length=255)
    caption: str = Field(default="", max_length=2000)
    # An existing figure bundle of this project to replace in place.
    figure_id: str | None = None
    # The bus carrier a capacity chart or the dispatch reads (AC when unset), or
    # the one energy_flows scopes to; a kind refuses one it does not read.
    bus_carrier: str | None = Field(default=None, max_length=64)
    quantity: Literal["installed", "optimal"] = "installed"
    # A pandas rule for the dispatch's time axis; chosen by the app when unset.
    resample: str | None = Field(default=None, max_length=8)


NetworkComparisonKind = Literal["capacity_compare", "cost_compare"]

# The most networks one comparison chart lines up: a bar group or a cost
# stack per network stays readable to about here.
MAX_COMPARISON_NETWORKS = 8


class AgentNetworkComparisonRequest(BaseModel):
    """One chart over several project networks, drawn from their records.

    The first id is the reference the summary's deltas are against.
    """

    network_ids: list[UUID] = Field(min_length=2, max_length=MAX_COMPARISON_NETWORKS)
    kind: NetworkComparisonKind
    name: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    caption: str = Field(default="", max_length=2000)
    # An existing figure bundle of this project to replace in place.
    figure_id: str | None = None
    bus_carrier: str | None = Field(default=None, max_length=64)
    quantity: Literal["installed", "optimal"] = "installed"

    @field_validator("network_ids")
    @classmethod
    def _distinct(cls, ids: list[UUID]) -> list[UUID]:
        seen: set[UUID] = set()
        for network_id in ids:
            if network_id in seen:
                msg = f"network_ids repeat {network_id}"
                raise ValueError(msg)
            seen.add(network_id)
        return ids


class AgentComparedNetwork(BaseModel):
    """One network of a comparison, with the label its bars carry."""

    id: UUID
    label: str
    solved: bool


class AgentNetworkQuery(BaseModel):
    sql: str = Field(min_length=1, max_length=QUERY_SQL_MAX_CHARS)


class AgentNetworkQueryResponse(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    views: list[str]


class AgentWorkflowClone(BaseModel):
    """Clone ``workflow`` at ``ref`` into the session project's workdir.

    ``workflow`` accepts a catalog model id or an http(s) git URL (unambiguous
    since a URL has a scheme). A null value falls back to the app's default
    workflow.
    """

    workflow: str | None = None
    ref: str | None = None


class AgentWorkflowClonedResponse(BaseModel):
    status: Literal["pending"] = "pending"
    task_id: str
    monitor_id: UUID


class AgentFigureCreatedResponse(BaseModel):
    """A session figure a turn attached (a static image, or the assumptions
    chart), rendered inline in chat under the session's own figure route."""

    figure_id: str
    name: str
    caption: str
    media_type: str


class AgentDrawnFigureResponse(AgentFigureBundleResponse):
    """A chart the app drew and stored as a project figure bundle: the bundle
    reference (id, project, title, `::figure` directive) plus the anchor it
    was drawn under and the numbers behind it, for the analyst's brief."""

    anchor: str
    caption: str = ""
    kind: str
    summary: dict[str, Any] = Field(default_factory=dict)
    # What the template did to the data (a unit scaled, a flat series).
    notes: list[str] = Field(default_factory=list)
    # The kind's own styling judgement, for the model to read while this
    # kind is what it draws; empty for a kind without one.
    guidance: str = ""


class AgentNetworkFigureResponse(AgentDrawnFigureResponse):
    """A drawn network figure plus the numbers behind it, for the brief."""

    kind: NetworkFigureKind


class AgentNetworkComparisonResponse(AgentDrawnFigureResponse):
    """A drawn comparison plus the numbers behind it, for the brief."""

    kind: NetworkComparisonKind
    # In the given order, the first the reference.
    networks: list[AgentComparedNetwork]


EfficiencyKindName = Literal["efficiency", "cop", "round_trip"]

# The most rows a chart carries at all (the request's own bound), and the
# most a planner's refinement keeps; the default plan is what the config
# and the settled sectors add up to.
MAX_CHART_TECHNOLOGIES = 40
MAX_PLAN_TECHNOLOGIES = 12


class AgentAssumptionsGroup(BaseModel):
    """One sector block of the assumptions chart: a label over its rows."""

    label: str = Field(min_length=1, max_length=40)
    technologies: list[str] = Field(min_length=1, max_length=MAX_CHART_TECHNOLOGIES)


class AgentAssumptionsPlan(BaseModel):
    """What the assumptions chart shows: the rows, their sector blocks, and
    how their efficiencies read.

    Technology ids are cost-table row names. The groups partition the
    technologies in the order drawn; a technology outside every group lands
    in a trailing "Other" block. Efficiency kinds are listed only where they
    differ from a plain efficiency; side products name the `efficiency-<x>`
    parameters of the row to draw as hollow points.
    """

    technologies: list[str] = Field(max_length=MAX_CHART_TECHNOLOGIES)
    groups: list[AgentAssumptionsGroup] = Field(default_factory=list, max_length=8)
    efficiency_kinds: dict[str, EfficiencyKindName] = Field(default_factory=dict)
    side_products: dict[str, list[str]] = Field(default_factory=dict)
    plain_summary: str = Field(default="", max_length=2000)


class AgentAssumptionsRequest(BaseModel):
    """What the consultant asks the assumptions figure to cover."""

    # Costs-table technology names; None draws the electricity config's carriers.
    technologies: list[str] | None = Field(
        default=None, max_length=MAX_CHART_TECHNOLOGIES
    )
    # Planning years; None takes the specs' settled planning_horizons.
    horizons: list[int] | None = Field(default=None, max_length=8)
    # A planner's refinement of the default plan; ignored with `technologies`.
    plan: AgentAssumptionsPlan | None = None


class AgentAssumptionsFigureResponse(AgentFigureCreatedResponse):
    """The stored assumptions chart plus the numbers it draws."""

    source: str
    horizons: list[int]
    technologies: list[str]
    numbers: dict[str, dict[str, dict[str, float | str | None]]]
    # The plan actually drawn, after validation against the cost data.
    plan: AgentAssumptionsPlan
    # What was dropped from the posted plan and which specs assumptions
    # were ignored, one sentence each.
    notes: list[str] = Field(default_factory=list)


class AgentAssumptionsCatalogueRow(BaseModel):
    """One cost-table row a plan may name."""

    id: str
    investment_unit: str
    # The raw attributes the data provides for the row.
    provides: list[str]
    # The `efficiency-<product>` parameters the row carries.
    side_products: list[str]
    source: str


class AgentAssumptionsCatalogueResponse(BaseModel):
    """The rows the cost data holds for the study's horizons and the plan the
    app would draw without a planner."""

    horizons: list[int]
    source: str
    default_plan: AgentAssumptionsPlan
    catalogue: list[AgentAssumptionsCatalogueRow]


class FigureRenderFailure(BaseModel):
    """The browser's report that a `figure.json` failed to render, e.g. a
    `showTip` probe throwing. Posted back so the next turn's history carries it."""

    error: str = Field(max_length=2000)


class AgentGalleryVariant(BaseModel):
    """One rendering of a gallery chart under a plausible production input."""

    label: str
    # What this variant shows going wrong, or that it is the intended shape.
    quirk: str
    # False only for the failure row's spec the server would refuse.
    validated: bool
    # The figure, or None when the template refused the input, in which case
    # `error` carries the refusal the analyst would have seen.
    spec: dict[str, Any] | None = None
    error: str | None = None


class AgentDrawFigureRequest(BaseModel):
    """A results chart drawn by a figure template from the analyst's numbers,
    stored as a project figure bundle under the anchor `name`."""

    name: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    caption: str = Field(default="", max_length=2000)
    kind: str
    data: dict[str, Any]
    # An existing figure bundle of this project to replace in place.
    figure_id: str | None = None
    # A project-dir-relative GeoJSON the analyst wrote (under
    # `.pypsa-app/charts/`), loaded into `data.regions` for a capacity map.
    regions_file: str | None = None


class AgentGalleryRow(BaseModel):
    """One chart the app can draw, with its variants; the Figures tab's row."""

    name: str
    description: str
    variants: list[AgentGalleryVariant]


class AgentWorkflowConfigsResponse(BaseModel):
    """The workflow clone's own config files, workdir-relative POSIX paths."""

    configs: list[str]


class AgentArtifactCheckResponse(BaseModel):
    """The specs check's verdict at one stage of the harness."""

    stage: Stage
    run_prefixes: list[str]
    specs: Verdict
    passed: bool


class AgentBundleSubmitResponse(BaseModel):
    """A submitted bundle: the one run that carries every scenario."""

    submission: int
    model: ModelName
    run_id: UUID
    name: str
    status: RunStatus
    configfile: str
    scenarios_file: str
    run_names: list[str]
    targets: list[str]
    shared_resources: AgentSharedResources
    manifest_path: str
    overlay_files: list[AgentOverlayFile] = Field(default_factory=list)
    # The run monitor armed on the dispatched run, which wakes the session.
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentVerifyPath(BaseModel):
    """One verify network of a scenario, workdir-relative."""

    stage: str
    path: str


class AgentBundlePreviewResponse(BaseModel):
    """What the next submit would dispatch, or why it would not.

    `passed` false carries the gate's findings and no submission fields;
    true carries the folded base config and scenarios file as text, the
    targets, every scenario's verify paths, the sharing decision and the
    snakemake arguments, exactly as submit would write them.
    """

    passed: bool
    findings: list[Finding] = Field(default_factory=list)
    submission: int | None = None
    model: ModelName | None = None
    run_names: list[str] = Field(default_factory=list)
    config_text: str | None = None
    scenarios_text: str | None = None
    targets: list[str] = Field(default_factory=list)
    verify: dict[str, list[AgentVerifyPath]] = Field(default_factory=dict)
    shared_resources: AgentSharedResources | None = None
    snakemake_args: list[str] = Field(default_factory=list)
    # The files submit would stitch onto the checkout before dispatching.
    overlay_files: list[AgentOverlayFile] = Field(default_factory=list)
