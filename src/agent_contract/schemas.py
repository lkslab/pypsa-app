"""Wire schemas between pypsa-app and the agent service."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_contract.knowledge import Model
from runner.percall.cell_run import CellRunRequest
from runner.percall.models import ExecConfig, ExecProject

ModelKind = Literal["chat", "decision"]


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    api_key: str | None = None
    base_url: str
    # A `decision` kind is legal only on the `decision` role.
    kind: ModelKind = "chat"


def role_config(roles: Mapping[str, ModelConfig], role: str) -> ModelConfig:
    """The model assigned to `role`, falling back to the primary chat model."""
    return roles.get(role, roles["chat"])


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    turn_token: str


class TextEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = "text"
    role: Literal["user", "assistant"]
    content: str


class RecordedEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["recorded"] = "recorded"
    messages: list[dict[str, Any]]


class SummaryEntry(BaseModel):
    """A condensed stand-in for the conversation before it."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["summary"] = "summary"
    content: str


HistoryEntry = Annotated[
    TextEntry | RecordedEntry | SummaryEntry, Field(discriminator="kind")
]


# The referee's stages, mirrored here since agent code never imports the app.
Stage = Literal["scoping", "pre-bundle", "post-oracle"]


WorkflowStatus = Literal["absent", "cloning", "ready", "failed"]


class SnapshotInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class ProjectNetwork(BaseModel):
    """One network of the project as the landing block lists it."""

    model_config = ConfigDict(extra="forbid")

    # The project-relative record path, the key every network tool takes.
    path: str
    name: str = ""
    # Optimisation results in the record (optimised capacities or flows).
    solved: bool = False
    # The study run that produced it, None for a network the user brought.
    run_id: str | None = None
    snapshots: SnapshotInfo | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    # The record's host path, the one deliberate path exposure in the payload:
    # the VM mounts it read-only for figure scripts (`runner.percall.vm`).
    record_path: str | None = None
    # Added to the project after the session's last completed reply, so the
    # landing block can mark it; False on a session's first turn.
    new_since_reply: bool = False


class ProjectDirInfo(ExecProject):
    workflow_url: str | None = None
    # Where the project's workflow clone stands at turn start, the backend's
    # `workflow_status`: the instruction text branches on it, so a failed
    # clone is relayed to the user rather than re-queued turn after turn.
    workflow_status: WorkflowStatus = "absent"
    # The failed clone's reason, client-facing text, when status is "failed".
    workflow_error: str | None = None
    # The repo basename the workflow url names, profiled or not.
    workflow_model: str | None = None
    # True when the app holds a curated profile for the workflow.
    profiled: bool = False
    # Where the session's study stands, computed by the backend from its
    # artifacts at turn start; picks the instruction block and the tools.
    stage: Stage = "scoping"
    # The landing state Bob reads: the project's networks and the session's
    # specs.yaml as written (None before anything wrote it). Richer entries
    # than the base `ExecProject` carries; `record_paths` below keeps the
    # percall seam's contract (every path readable) by filtering the missing.
    networks: list[ProjectNetwork] = Field(default_factory=list)  # type: ignore[assignment]
    specs: str | None = None

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a VM's
        read-only mounts (`runner.percall.vm.tool_volumes`)."""
        return [Path(n.record_path) for n in self.networks if n.record_path]


class BackendInfo(BaseModel):
    """A compute backend the user may run on, as the model sees it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    # The backend a run lands on when the run tool names none.
    default: bool


class KnowledgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: str
    model: Model | None = None


class ArmedMonitor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["run", "task"]
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


class MonitorContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    armed: list[ArmedMonitor] = Field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the reconcile tick fired
    # or expired but never got to deliver as its own turn).
    notes: list[str] = Field(default_factory=list)


class TitlePlan(BaseModel):
    """What the agent titles after a turn: a first title or a drift check."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["first", "drift"]
    user_text: str
    name_project: bool = False
    # The drift check's input: the current title and the recent exchanges.
    state: str | None = None


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    message_id: str
    user_id: str
    prompt: str
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    # The skills in effect at turn start: the session's recorded skills
    # (`AgentSession.skills`) as the turn opened.
    skills: list[str] = Field(default_factory=list)
    study_type: str | None = None
    # The subset of `skills` the user invoked.
    invoked_skills: list[str] = Field(default_factory=list)
    monitors: MonitorContext | None = None
    # A role left out falls back to `chat`, which is required.
    roles: dict[str, ModelConfig]
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None
    backends: list[BackendInfo] = Field(default_factory=list)
    # True in local mode, where the user may register backends from chat.
    local_mode: bool = False
    # The api's `agent_turn_timeout`, which the agent's job enforces.
    timeout: float = 300.0
    title: TitlePlan | None = None

    @model_validator(mode="after")
    def _check_invoked_skills(self) -> Self:
        extra = set(self.invoked_skills) - set(self.skills)
        if extra:
            msg = f"invoked_skills not in skills: {sorted(extra)}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_roles(self) -> Self:
        chat = self.roles.get("chat")
        if chat is None:
            msg = "roles must carry a 'chat' model"
            raise ValueError(msg)
        if chat.kind != "chat":
            msg = "the 'chat' role must be a chat model"
            raise ValueError(msg)
        for name, config in self.roles.items():
            if config.kind == "decision" and name != "decision":
                msg = f"role {name!r} cannot use a decision model"
                raise ValueError(msg)
        return self


class CellRunJob(BaseModel):
    """A report cell run the agent runs detached, pushing its events to the api."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    report_id: str
    push_url: str
    token: str
    # The api's `report_run_job_timeout`, which the agent's job enforces.
    timeout: float
    # The run row's created_at (db clock) as a timestamp: the agent keeps the
    # newest of two hand-overs for one report, whatever order they arrive in.
    ordered_at: float
    run: CellRunRequest


class PushEvent(BaseModel):
    """One numbered turn event the agent pushes to the api."""

    seq: int = Field(ge=1)
    event: str
    data: dict[str, Any]


class PushBatch(BaseModel):
    """A contiguous run of events, optionally closing the job. Empty is a keepalive."""

    events: list[PushEvent]
    final: Literal["complete", "error", "cancelled"] | None = None

    @model_validator(mode="after")
    def _contiguous(self) -> Self:
        for prev, event in zip(self.events, self.events[1:], strict=False):
            if event.seq != prev.seq + 1:
                msg = "event seqs must be contiguous"
                raise ValueError(msg)
        return self


class PushAck(BaseModel):
    """The api's answer to a push: how far it holds, and whether to stop."""

    acked_seq: int
    cancel: bool


class ToolSpec(BaseModel):
    """One tool as the model sees it."""

    name: str
    description: str
    parameters: dict[str, Any]
