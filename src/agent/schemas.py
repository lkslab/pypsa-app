"""Wire schemas between pypsa-app and the agent service."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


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


class KnowledgeConfig(BaseModel):
    root: str


class TurnRequest(BaseModel):
    session_id: str
    message_id: str
    user_id: str
    prompt: str = Field(min_length=1)
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    active_skill: str | None = None
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None
