"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from pypsa_app.backend.models import DEFAULT_SESSION_NAME, RunStatus
from pypsa_app.backend.referee.bundle import ModelName
from pypsa_app.backend.referee.verdict import Stage, Verdict
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.services.networks.sql import QUERY_SQL_MAX_CHARS
from pypsa_app.backend.services.refs import network_ref, report_ref, run_ref


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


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
    # The report this session's saves land in: bound at creation, or set
    # lazily on the session's first write. Null until either happens.
    report_id: UUID | None = None
    # Set only on a subagent's own child session.
    subagent_name: str | None = None
    parent_message_id: UUID | None = None
    parent_session_id: UUID | None = None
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
    # Set by the route, not the ORM, every primary agent the caller may
    # switch this session to, from ``contract.agent_options()``.
    agent_options: list[AgentOptionResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly.

    A set ``report_id`` must name a report already in that project. It binds
    the new session to it so the assistant's saves land there.
    """

    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID
    instructions: str | None = Field(default=None, max_length=64_000)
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
    """Activate a primary agent, validated against the registry
    (`is_known_agent`), never a hardcoded set, so a future agent slots in
    without a schema change.
    """

    agent: str = Field(min_length=1, max_length=64)


class AgentActivatedResponse(BaseModel):
    active_agent: str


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

    model_config = ConfigDict(from_attributes=True)


class AgentMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=32_000)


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


class AgentReportCreate(BaseModel):
    """``name`` omitted keeps the report's current name (or, on the first
    save, names it after the session). ``updated_at`` is the concurrency
    token a later save must echo, required once the session already has a
    report and ignored for the first save that creates one."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    markdown: str = Field(max_length=200_000)
    updated_at: datetime | None = None


class AgentReportCreatedResponse(BaseModel):
    report_id: UUID
    name: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return report_ref(self.report_id)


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


class AgentRunStatusResponse(BaseModel):
    run_id: UUID
    status: str
    exit_code: int | None = None
    jobs_finished: int | None = None
    total_job_count: int | None = None
    completed_at: datetime | None = None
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


class AgentNetworkListItem(BaseModel):
    """One network the agent may query, scoped to the session's project.

    `record_path` is the one deliberate path exposure in the agent-facing
    surface, a sandboxed script needs it.
    """

    id: UUID
    name: str
    record_path: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return network_ref(self.id)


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
    figure_id: str
    name: str
    caption: str
    media_type: str


class AgentBaselineRequest(BaseModel):
    """Ensure the session project's baseline run for a model and variant."""

    model: ModelName = "pypsa-eur"
    variant: str = "config.yaml"
    backend_id: UUID | None = None


class AgentBaselineResponse(BaseModel):
    run_id: UUID
    name: str
    status: RunStatus
    variant: str
    solved_path: str
    ready: bool
    created: bool
    # Null only when the found or dispatched run is already terminal.
    monitor_id: UUID | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentBaselineVariants(BaseModel):
    model: ModelName
    variants: list[str]


class AgentWorkflowConfigsResponse(BaseModel):
    """The workflow clone's own config files, workdir-relative POSIX paths."""

    configs: list[str]


class AgentArtifactCheckResponse(BaseModel):
    """The report and tracker checks' verdicts at one stage of the harness."""

    stage: Stage
    run_prefix: str | None
    report: Verdict
    tracker: Verdict
    passed: bool


class AgentBundleSubmitResponse(BaseModel):
    """Where a submitted bundle run landed and what it will build."""

    run_id: UUID
    name: str
    status: RunStatus
    model: ModelName
    variant: str
    configfile: str
    targets: list[str]
    manifest_path: str
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)
