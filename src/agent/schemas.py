"""Wire schemas between pypsa-app and the agent service."""

from typing import Literal

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    provider: Literal["anthropic", "openai", "openai_compatible"]
    model: str
    api_key: str | None = None
    base_url: str | None = None


class AppConfig(BaseModel):
    base_url: str
    turn_token: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class TurnRequest(BaseModel):
    session_id: str
    messages: list[ChatMessage] = Field(min_length=1)
    model: ModelConfig
    app: AppConfig
