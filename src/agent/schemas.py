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


class ProjectDirInfo(BaseModel):
    project_id: str
    workflow_url: str | None = None
    workdir: str


class KnowledgeConfig(BaseModel):
    root: str


class ArmedMonitor(BaseModel):
    id: str
    kind: Literal["run", "task"]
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


class TurnRequest(BaseModel):
    session_id: str
    message_id: str
    user_id: str
    prompt: str = Field(min_length=1)
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    active_skill: str | None = None
    monitors: MonitorContext | None = None
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None
