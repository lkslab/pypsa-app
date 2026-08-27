"""Runtime settings request/response schemas."""

from pydantic import BaseModel


class AgentLLMSettingsResponse(BaseModel):
    models: list[str]
    api_key: str | None
    base_url: str
    # True when the resolved config is usable, per agent_llm_config.
    configured: bool


class AgentLLMSettingsUpdate(BaseModel):
    # A null field clears that override back to the env default.
    models: list[str] | None = None
    api_key: str | None = None
    base_url: str | None = None
