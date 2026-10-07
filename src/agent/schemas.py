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
    # "decision" marks a purpose-built decision model, legal only on the
    # "decision" role; every other role is served by a chat model.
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


class ProjectNetworkInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    record_path: str


Stage = Literal["scoping", "pre-bundle", "post-oracle"]


class ProjectDirInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    workflow_url: str | None = None
    workdir: str
    networks: list[ProjectNetworkInfo] = Field(default_factory=list)
    # The run live on the project when this was built (turn start, figure or
    # report job); its presence makes the workdir mount read-only.
    live_run_id: str | None = None
    # The study stage at turn open (a snapshot); None where no session backs
    # the payload (figure and report jobs).
    stage: Stage | None = None

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a VM's
        read-only mounts (`agent.vm.tool_volumes`)."""
        return [Path(n.record_path) for n in self.networks]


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
    skills: list[str] = Field(default_factory=list)
    monitors: MonitorContext | None = None
    # Role name -> model: "chat" (required), "title", "decision",
    # "subagent:<name>". A role left out falls back to "chat".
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
