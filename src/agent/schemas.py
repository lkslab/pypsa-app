"""Wire schemas between pypsa-app and the agent service."""

from typing import Literal

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    model: str
    api_key: str | None = None
    base_url: str


class AppConfig(BaseModel):
    base_url: str
    turn_token: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ExecConfig(BaseModel):
    projects_root: str
    python: str
    timeout: int
    output_cap: int
    default_repo_url: str


class ProjectDirInfo(BaseModel):
    project_id: str
    workflow_url: str | None = None


class TurnRequest(BaseModel):
    session_id: str
    messages: list[ChatMessage] = Field(min_length=1)
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
