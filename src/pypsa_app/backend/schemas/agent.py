"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from agent_contract.skills import SKILL_NAMES, SkillName
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, RunStatus
from pypsa_app.backend.referee.verdict import Finding, Stage, Verdict
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.figures import AgentFigureBundleResponse
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.statistics import (
    MAX_AGENT_STATISTICS_NETWORKS,
    MAX_BATCH_SPECS,
)
from pypsa_app.backend.services.charts.definition import ChartDefinition
from pypsa_app.backend.services.networks.sql import QUERY_SQL_MAX_CHARS
from pypsa_app.backend.utils.allowlists import StatisticName
from pypsa_app.backend.utils.refs import network_ref, report_ref, run_ref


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
    """A write to the session's report, rendered as a chip linking it."""

    type: Literal["report-ref"]
    report_id: UUID
    name: str


class SkillPart(BaseModel):
    """A skill the user invoked directly, shown as a chip on their message."""

    type: Literal["skill"]
    name: SkillName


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
    network: str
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


class ChartPart(BaseModel):
    """A chart a turn created: its definition, drawn live in chat."""

    type: Literal["chart"]
    project_id: UUID
    definition: ChartDefinition
    title: str
    directive: str


MessagePart = Annotated[
    TextPart
    | SkillPart
    | ToolCallPart
    | ReportRefPart
    | RunRefPart
    | TaskRefPart
    | ChangeCardPart
    | FigurePart
    | PlotPart
    | CustomFigurePart
    | ChartPart,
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
    """One armed or settled watch over a run or Prefect task."""

    id: UUID
    kind: Literal["run", "task"]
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


class AgentMonitorArm(BaseModel):
    """Arm a watch over a run or task the caller did not itself start."""

    subject_id: UUID
    # Seconds. Left unset, a task gets its default deadline and a run none.
    timeout: int | None = Field(default=None, ge=1, le=7200)


class AgentSessionResponse(BaseModel):
    id: UUID
    name: str
    # Null means the instance default model.
    model: str | None
    project_id: UUID
    instructions: str | None = None
    study_type: str | None = None
    skills: list[SkillName] = Field(default_factory=list)
    invoked_skills: list[SkillName] = Field(default_factory=list)

    @field_validator("skills", "invoked_skills", mode="before")
    @classmethod
    def _drop_unknown_skills(cls, names: Any) -> Any:
        # A stored name the tree no longer carries is dropped, as the agent loop does.
        if not isinstance(names, list):
            return names
        return [name for name in names if name in SKILL_NAMES]

    # The report this session's saves land in: bound at creation, or set
    # lazily on the session's first write.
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

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly.

    ``study_type`` is the landing tile the chat was opened from, validated
    against the registry (`is_known_study_type`) and fixed for the session's
    life: there is no field for it on ``AgentSessionUpdate``.

    A set ``report_id`` must name a report already in that project. It binds
    the new session to it so the assistant's saves land there.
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
    # The caller's own rating on this message, hydrated by the route from
    # `Feedback`, never the ORM message row itself. None means unrated.
    rating: Literal[1, -1] | None = None
    # Set only on the session's last reply when its prompt has two or more
    # completed versions: this row's 1-based place among them, and their count.
    version_index: int | None = None
    version_count: int | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentMessageCreate(BaseModel):
    content: str = Field(max_length=32_000)
    # A skill to load with this message, which lets content be blank.
    skill: SkillName | None = None

    @model_validator(mode="after")
    def _content_unless_skill(self) -> Self:
        if self.skill is None and not self.content.strip():
            msg = "content must not be blank"
            raise ValueError(msg)
        return self


class TurnStartedResponse(BaseModel):
    message_id: UUID


class AgentReportResponse(BaseModel):
    """The session's bound report as the back channel hands it to the model,
    ``updated_at`` doubling as the optimistic-concurrency token a later
    ``save_report`` call must echo back."""

    report_id: UUID
    name: str
    markdown: str
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return report_ref(self.report_id)


class AgentReportSave(BaseModel):
    """``updated_at`` is the concurrency token a save must echo, required once
    the session already has a report and ignored for the first save that
    creates one."""

    markdown: str = Field(max_length=200_000)
    updated_at: datetime | None = None


class AgentReportEdit(BaseModel):
    """Replace one unique snippet of the current text. An empty ``old_string``
    matches only an empty document, so it writes the first text."""

    old_string: str = Field(max_length=200_000)
    new_string: str = Field(max_length=200_000)


class AgentReportSaved(BaseModel):
    """A save's receipt: the report and the token for the next save."""

    report_id: UUID
    name: str
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return report_ref(self.report_id)


class ActiveVersionRequest(BaseModel):
    # 1-based position among the last reply's completed versions, oldest first.
    index: int = Field(ge=1)


class AgentRunCreate(BaseModel):
    configfile: str = Field(min_length=1, max_length=512)
    targets: list[str] | None = None
    snakemake_args: list[str] | None = None
    # A name from the caller's own backends, omitted picks the default.
    backend: str | None = None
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


class AgentStagedFile(BaseModel):
    """One file a submission stages in its own directory: a method payload's
    rule or script, or the bundle's own code, rule or data change."""

    # Relative to the submission's staging directory.
    path: str
    # What the file is for (rule, script, data, ...).
    role: str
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
    # The settlement's warn and fail findings on this scenario (a cap that
    # did not bind, a change that did not land, an assert that failed);
    # empty before settlement and on a clean pass.
    findings: list[Finding] = Field(default_factory=list)


class AgentRunCancelResponse(BaseModel):
    run_id: UUID
    status: str
    # False when the run had already settled.
    cancelled: bool


class AgentRunJob(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AgentRunStatusResponse(BaseModel):
    run_id: UUID
    status: str
    kind: str
    exit_code: int | None = None
    jobs_finished: int | None = None
    total_job_count: int | None = None
    completed_at: datetime | None = None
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
    # The files the submission staged in its directory; empty for a
    # config-only submission and for any other run.
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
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
    # Jobs executing now, then the last few finished ones, newest first.
    running_jobs: list[AgentRunJob] = Field(default_factory=list)
    recent_jobs: list[AgentRunJob] = Field(default_factory=list)
    # Last `log_lines` console lines when asked for; a failed run's failure
    # tail (the resume message's lines) otherwise. Null without either.
    log_tail: str | None = None
    # False for a UI-started run or one another session dispatched.
    dispatched_by_session: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentNetworkSnapshots(BaseModel):
    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class AgentNetworkListed(BaseModel):
    """One project network as the agent and the landing block see it."""

    # The project-relative record path, the key every network tool takes.
    path: str
    name: str
    # Read off the record's output frames: optimised capacities or flows.
    solved: bool
    run_id: UUID | None = None
    snapshots: AgentNetworkSnapshots | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return network_ref(self.path)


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
    # Project-relative record paths from the networks listing.
    paths: list[str] = Field(min_length=1, max_length=MAX_AGENT_STATISTICS_NETWORKS)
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

    paths: list[str] = Field(min_length=2, max_length=MAX_COMPARISON_NETWORKS)
    kind: NetworkComparisonKind
    name: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    caption: str = Field(default="", max_length=2000)
    # An existing figure bundle of this project to replace in place.
    figure_id: str | None = None
    bus_carrier: str | None = Field(default=None, max_length=64)
    quantity: Literal["installed", "optimal"] = "installed"

    @field_validator("paths")
    @classmethod
    def _distinct(cls, paths: list[str]) -> list[str]:
        seen: set[str] = set()
        for path in paths:
            if path in seen:
                msg = f"paths repeat {path}"
                raise ValueError(msg)
            seen.add(path)
        return paths


class AgentComparedNetwork(BaseModel):
    """One network of a comparison, with the label its bars carry."""

    path: str
    label: str
    solved: bool


class AgentNetworkQuery(BaseModel):
    path: str
    sql: str = Field(min_length=1, max_length=QUERY_SQL_MAX_CHARS)


class AgentNetworkQueryResponse(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    views: list[str]


class AgentWorkflowClone(BaseModel):
    """Clone ``workflow`` at ``ref`` into the session project's workdir.

    ``workflow`` accepts a profiled model id or an http(s) git URL (unambiguous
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


class AgentLiveRunResponse(BaseModel):
    """The run currently blocking workdir writes, all null when idle."""

    run_id: UUID | None
    status: str | None
    name: str | None
    cancellable: bool


class AgentWorkflowConfigsResponse(BaseModel):
    """The workflow clone's own config files, workdir-relative POSIX paths."""

    configs: list[str]


class AgentBackendCreate(BaseModel):
    """Register a slurm-ssh backend from an ssh alias (local mode only)."""

    alias: str = Field(min_length=1)
    name: str | None = None
    remote_root: str | None = None


class AgentBackendCreatedResponse(BaseModel):
    """The entry written, and whether the cluster's Snakemake profile was found."""

    name: str
    entry: str
    profile_found: bool
    profile_hint: str | None


class AgentArtifactCheckResponse(BaseModel):
    """The specs check's verdict at one stage of the harness."""

    stage: Stage
    run_prefixes: list[str]
    specs: Verdict
    passed: bool


class AgentBundleSubmitRequest(BaseModel):
    """Submit the session's bundle, optionally naming the backend. With
    `submission`, dispatch that staged submission instead of staging anew."""

    backend: str | None = None
    submission: int | None = None


class AgentBundleStageResponse(BaseModel):
    """A submission materialized in its own dir, not yet dispatched: what the
    agent dry-runs before `submit`."""

    submission: int
    model: str
    configfile: str
    scenarios_file: str
    run_names: list[str]
    targets: list[str]
    # The profile's flags plus the targets, what the run hands snakemake.
    snakemake_args: list[str]
    shared_resources: AgentSharedResources
    manifest_path: str
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
    bundle_sha256: str


class AgentBundleSubmitResponse(BaseModel):
    """A submitted bundle: the one run that carries every scenario."""

    submission: int
    model: str
    run_id: UUID
    name: str
    status: RunStatus
    configfile: str
    scenarios_file: str
    run_names: list[str]
    targets: list[str]
    shared_resources: AgentSharedResources
    manifest_path: str
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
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
    model: str | None = None
    run_names: list[str] = Field(default_factory=list)
    config_text: str | None = None
    scenarios_text: str | None = None
    targets: list[str] = Field(default_factory=list)
    verify: dict[str, list[AgentVerifyPath]] = Field(default_factory=dict)
    shared_resources: AgentSharedResources | None = None
    snakemake_args: list[str] = Field(default_factory=list)
    # The files submit would stage in the submission directory.
    staged_files: list[AgentStagedFile] = Field(default_factory=list)
