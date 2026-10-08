"""Wire schemas between pypsa-app and the agent service."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


HistoryEntry = Annotated[TextEntry | RecordedEntry, Field(discriminator="kind")]


class ExecConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    python: str
    timeout: int
    output_cap: int
    default_repo_url: str
    dryrun_timeout: int
    report_run_timeout: int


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

    id: str
    name: str = ""
    # Optimisation results in the record (optimised capacities or flows).
    solved: bool = False
    # The study run that produced it, None for a network the user brought.
    source_run_id: str | None = None
    snapshots: SnapshotInfo | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    created_at: str | None = None
    # The record has gone from disk: listed, never readable.
    record_missing: bool = False
    # The record's host path, the one deliberate path exposure in the payload:
    # the VM mounts it read-only for figure scripts (`agent.vm`).
    record_path: str | None = None
    # Added to the project after the session's last completed reply, so the
    # landing block can mark it; False on a session's first turn.
    new_since_reply: bool = False


# The name main's sandbox and figure tools know the landing entry by.
ProjectNetworkInfo = ProjectNetwork


class ProjectDirInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    workflow_url: str | None = None
    workdir: str
    # Where the project's workflow clone stands at turn start, the backend's
    # `workflow_status`: the instruction text branches on it, so a failed
    # clone is relayed to the user rather than re-queued turn after turn.
    workflow_status: WorkflowStatus = "absent"
    # The failed clone's reason, client-facing text, when status is "failed".
    workflow_error: str | None = None
    # Where the session's study stands, computed by the backend from its
    # artifacts at turn start; picks the instruction block and the tools.
    stage: Stage = "scoping"
    # The landing state Bob reads: the project's networks and the session's
    # specs.yaml as written (None before anything wrote it).
    networks: list[ProjectNetwork] = Field(default_factory=list)
    specs: str | None = None
    # The run live on the project when this was built (turn start, figure or
    # report job); its presence makes the workdir mount read-only.
    live_run_id: str | None = None

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a VM's
        read-only mounts (`agent.vm.tool_volumes`)."""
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
