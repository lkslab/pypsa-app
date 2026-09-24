"""Wire schemas between pypsa-app and the agent service."""

from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator


class ModelConfig(BaseModel):
    model: str
    api_key: str | None = None
    base_url: str


class AppConfig(BaseModel):
    base_url: str
    turn_token: str


class TextEntry(BaseModel):
    kind: Literal["text"] = "text"
    role: Literal["user", "assistant"]
    content: str


class RecordedEntry(BaseModel):
    kind: Literal["recorded"] = "recorded"
    messages: list[dict[str, Any]]


HistoryEntry = Annotated[TextEntry | RecordedEntry, Field(discriminator="kind")]


class ExecConfig(BaseModel):
    python: str
    timeout: int
    output_cap: int
    default_repo_url: str
    dryrun_timeout: int


# The referee's stages, mirrored here since agent code never imports the app.
Stage = Literal["scoping", "pre-bundle", "post-oracle"]


WorkspaceStatus = Literal["absent", "pending", "ready", "failed"]


class SnapshotInfo(BaseModel):
    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class ProjectNetwork(BaseModel):
    """One network of the project as the landing block lists it."""

    id: str
    name: str = ""
    # Optimisation results in the record (optimised capacities or flows).
    solved: bool = False
    # The study run that produced it, None for a network the user brought.
    source_run_id: str | None = None
    snapshots: SnapshotInfo | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    # The record's host path, the one deliberate path exposure in the payload:
    # the sandbox mounts it read-only for figure scripts (`agent.sandbox`).
    record_path: str | None = None
    # Added to the project after the session's last completed reply, so the
    # landing block can mark it; False on a session's first turn.
    new_since_reply: bool = False


# The name main's sandbox and figure tools know the landing entry by.
ProjectNetworkInfo = ProjectNetwork


class ProjectDirInfo(BaseModel):
    project_id: str
    workflow_url: str | None = None
    workdir: str
    # Where the project's workflow clone stands at turn start, the backend's
    # `workspace_status`: the instruction text branches on it, so a failed
    # clone is relayed to the user rather than re-queued turn after turn.
    workspace_status: WorkspaceStatus = "absent"
    # The failed clone's reason, client-facing text, when status is "failed".
    workspace_error: str | None = None
    # Where the session's study stands, computed by the backend from its
    # artifacts at turn start; picks the instruction block and the tools.
    stage: Stage = "scoping"
    # The landing state Bob reads: the project's networks and the session's
    # specs.yaml as written (None before anything wrote it).
    networks: list[ProjectNetwork] = Field(default_factory=list)
    specs: str | None = None

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a sandbox's
        read-only mounts (`agent.sandbox.tool_volumes`)."""
        return [Path(n.record_path) for n in self.networks if n.record_path]


class KnowledgeConfig(BaseModel):
    root: str


class ArmedMonitor(BaseModel):
    id: str
    kind: Literal["run", "task", "subagent"]
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


class MonitorContext(BaseModel):
    armed: list[ArmedMonitor] = Field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the reconcile tick fired
    # or expired but never got to deliver as its own turn).
    notes: list[str] = Field(default_factory=list)


class SubagentBlock(BaseModel):
    """A dispatched subagent call, replayed as a turn of its own.

    `depth` counts nesting (a subagent's own dispatch of a peer increments
    it), checked against `agent.subagents.DEPTH_CAP` before any run starts.
    """

    name: str
    input: dict[str, Any]
    call_id: str | None = None
    depth: int = 1


class TurnRequest(BaseModel):
    session_id: str
    message_id: str
    user_id: str
    prompt: str | None = None
    subagent: SubagentBlock | None = None
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    active_skill: str | None = None
    study_type: str | None = None
    monitors: MonitorContext | None = None
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None

    @model_validator(mode="after")
    def _prompt_required(self) -> Self:
        """At least one of `prompt` and `subagent` must be set.

        A subagent-block payload with no `prompt` derives its own opening
        message from the input (`render_prompt`); one that carries both is a
        resumed child turn, where `prompt` is the new user message laid over
        `subagent`'s recorded history.
        """
        if self.subagent is None and not self.prompt:
            msg = "prompt is required when subagent is not set"
            raise ValueError(msg)
        return self
