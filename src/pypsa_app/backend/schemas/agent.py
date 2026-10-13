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
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, MessageStatus, RunStatus
from pypsa_app.backend.referee.verdict import Stage, Verdict
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.services.networks.sql import QUERY_SQL_MAX_CHARS
from pypsa_app.backend.utils.refs import report_ref, run_ref


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    # Set on a subagent's own tool call: its agent name and the parent call id.
    agent: str | None = None
    parent_id: str | None = None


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


class ChartPart(BaseModel):
    """A stored chart a turn created, drawn live from its recipe in chat."""

    type: Literal["chart"]
    chart_id: str
    project_id: UUID
    title: str
    directive: str


class ReportRefPart(BaseModel):
    """A write to the session's report, rendered as a chip linking it."""

    type: Literal["report-ref"]
    report_id: UUID
    name: str


class CompactionPart(BaseModel):
    """Marks the turn that compacted the history. The summary stays on the row."""

    type: Literal["compaction"]


MessagePart = Annotated[
    TextPart
    | SkillPart
    | ToolCallPart
    | RunRefPart
    | TaskRefPart
    | ChangeCardPart
    | FigurePart
    | ChartPart
    | ReportRefPart
    | CompactionPart,
    Field(discriminator="type"),
]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)


# "event" is a system-injected turn (e.g. a resume payload), fed to the model as user.
MessageRole = Literal["user", "assistant", "event"]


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
    # lazily on the session's first write. Null until either happens.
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


class ActiveVersionRequest(BaseModel):
    # 1-based position among the last reply's completed versions, oldest first.
    index: int = Field(ge=1)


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
    # The config the run was dispatched with, so a caller can re-validate it.
    configfile: str | None = None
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
    # Jobs executing now, then the last few finished ones, newest first.
    running_jobs: list[AgentRunJob] = Field(default_factory=list)
    recent_jobs: list[AgentRunJob] = Field(default_factory=list)
    # Last `log_lines` console lines, null when none were asked for.
    log_tail: str | None = None
    # False for a UI-started run or one another session dispatched.
    dispatched_by_session: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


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
    figure_id: str
    name: str
    caption: str
    media_type: str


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
    run_prefix: str | None
    specs: Verdict
    passed: bool


class AgentBundleSubmitRequest(BaseModel):
    """Submit the session's bundle, optionally naming the backend."""

    backend: str | None = None


class AgentBundleSubmitResponse(BaseModel):
    """Where a submitted bundle run landed and what it will build."""

    run_id: UUID
    name: str
    status: RunStatus
    model: str
    configfile: str
    targets: list[str]
    manifest_path: str
    monitor_id: UUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)
