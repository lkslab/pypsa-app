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


class ProjectDirInfo(BaseModel):
    project_id: str
    workflow_url: str | None = None
    workdir: str


class KnowledgeConfig(BaseModel):
    root: str
    token: str | None = None
    # False: root is a working checkout the operator edits in place, used as-is
    # and never fetched or reset to the pinned revision.
    pinned: bool = True


class TurnRequest(BaseModel):
    session_id: str
    prompt: str = Field(min_length=1)
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None
