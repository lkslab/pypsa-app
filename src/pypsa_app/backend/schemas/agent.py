"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.models import DEFAULT_SESSION_NAME, RunStatus
from pypsa_app.backend.referee.bundle import ModelName
from pypsa_app.backend.referee.verdict import Stage, Verdict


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


class ReportRefPart(BaseModel):
    type: Literal["report-ref"]
    report_id: UUID
    name: str


class RunRefPart(BaseModel):
    type: Literal["run-ref"]
    run_id: UUID
    name: str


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
    # The interactive (figure.html) sibling of a rendered card, blank for a
    # plain upload.
    interactive_id: str = ""


MessagePart = Annotated[
    TextPart | ToolCallPart | ReportRefPart | RunRefPart | ChangeCardPart | FigurePart,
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


class PendingRun(BaseModel):
    """The session's one non-terminal, not-yet-resumed run. Drives the waiting UI."""

    run_id: UUID
    status: str


class AgentSessionResponse(BaseModel):
    id: UUID
    name: str
    # Null means the instance default model.
    model: str | None
    project_id: UUID | None = None
    instructions: str | None = None
    created_at: datetime
    updated_at: datetime
    # Set by the route, not the ORM. Null unless a linked run is still in flight.
    pending_run: PendingRun | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID | None = None
    instructions: str | None = Field(default=None, max_length=64_000)


class AgentSessionUpdate(BaseModel):
    """Null model resets the session to the instance default.

    An omitted ``project_id`` leaves the attachment alone, null detaches.
    An omitted ``instructions`` leaves it alone, null clears it, the same
    omitted-vs-null contract as ``project_id``.
    A null ``name`` is a no-op; only a real value renames.
    """

    name: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID | None = None
    instructions: str | None = Field(default=None, max_length=64_000)


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    parts: AgentMessageParts
    status: MessageStatus
    created_at: datetime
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


class AgentReportCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    markdown: str = Field(max_length=200_000)


class AgentReportCreatedResponse(BaseModel):
    report_id: UUID
    name: str


class AgentRunCreate(BaseModel):
    configfile: str = Field(min_length=1, max_length=512)
    targets: list[str] | None = None
    snakemake_args: list[str] | None = None
    backend_id: UUID | None = None


class AgentRunCreatedResponse(BaseModel):
    run_id: UUID
    # RunStatus serializes to its value since it is a StrEnum.
    status: str
    name: str


class AgentSiblingRun(BaseModel):
    """One run of a bundle submission, as its siblings see it."""

    run_id: str
    scenario: str
    status: str
    verdict: str | None = None
    network_path: str | None = None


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
    # A bundle run's network, workdir-relative, once it exists, with the
    # run's scenario, its submission and every sibling run of that
    # submission, for the results analyst; null / empty for any other run.
    network_path: str | None = None
    model: str | None = None
    scenario: str | None = None
    submission: int | None = None
    # The run's configfile, workdir-relative, for a dry run of the same config.
    configfile: str | None = None
    siblings: list[AgentSiblingRun] = Field(default_factory=list)


class AgentNetworkPromotedResponse(BaseModel):
    network_id: UUID
    name: str


class AgentWorkspaceCreate(BaseModel):
    """Create the session project's workspace, cloning ``workflow`` at ``ref``.

    A null ``workflow`` falls back to the project's pinned workflow, or the
    app's default workflow when the project has no pin yet.
    """

    workflow: str | None = None
    ref: str | None = None


class AgentWorkspaceCreatedResponse(BaseModel):
    status: Literal["pending"] = "pending"
    task_id: str


class AgentFigureCreatedResponse(BaseModel):
    figure_id: str
    name: str
    caption: str
    media_type: str
    interactive_id: str = ""


class FigureSource(BaseModel):
    """One network a card reads: a bundle run's picked network or a workdir
    file, resolved to a path before the shell-out."""

    kind: Literal["run", "network"]
    # kind == "run": one of the session's bundle runs
    run_id: UUID | None = None
    # kind == "network": workdir-relative
    path: str | None = None
    # A set card's label for this network; defaults to the run's scenario or
    # the file's stem.
    label: str | None = None


class RenderedFigure(BaseModel):
    """One card render's result, ready to hand back to the agent."""

    figure_id: str
    interactive_id: str
    name: str
    caption: str
    media_type: str = "image/png"
    plot_id: str
    params: dict[str, Any]
    numbers: dict[str, Any]
    source: dict[str, Any]


class FigureRenderRequest(BaseModel):
    """Render a plot card into the session's figures dir."""

    plot_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    # One source for a single-network card, two for a pair card, two or
    # more for a set card; the first is the reference.
    sources: list[FigureSource] = Field(min_length=1)
    # Single-network cards only: the network the figure compares against.
    reference: FigureSource | None = None
    slug: str | None = Field(None, pattern=r"^[a-z0-9_-]{1,40}$")


class AgentFigureRenderedResponse(RenderedFigure):
    """A rendered card's result, returned to the agent."""


class AgentArtifactCheckResponse(BaseModel):
    """The report and tracker checks' verdicts at one stage of the harness."""

    stage: Stage
    run_prefixes: list[str]
    report: Verdict
    tracker: Verdict
    passed: bool


class AgentBundleRunSubmitted(BaseModel):
    """Where one scenario's run landed and what it will build."""

    run_id: UUID
    name: str
    status: RunStatus
    scenario: str
    configfile: str
    targets: list[str]
    manifest_path: str


class AgentBundleSubmitResponse(BaseModel):
    """A submitted bundle: one run per scenario, in scenario order."""

    submission: int
    model: ModelName
    runs: list[AgentBundleRunSubmitted]
