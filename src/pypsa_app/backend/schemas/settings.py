"""Instance-wide assistant connection and curated-model schemas."""

from pydantic import BaseModel


class AgentLLMSettingsResponse(BaseModel):
    base_url: str
    # Whether a key resolves (saved or env), never the key itself.
    has_api_key: bool
    # True when a connection resolves and at least one model is allowed.
    configured: bool


class AgentLLMSettingsUpdate(BaseModel):
    # An omitted field is left unchanged (the route reads
    # model_dump(exclude_unset=True)); a null or blank field clears that
    # override back to the env default.
    base_url: str | None = None
    api_key: str | None = None


class AgentModelEntry(BaseModel):
    id: str
    context_length: int | None
    enabled: bool
    default: bool
    available: bool


class AgentModelsResponse(BaseModel):
    models: list[AgentModelEntry]
    error: str | None


class AgentModelUpdate(BaseModel):
    # The id travels in the body, since provider ids contain slashes.
    id: str
    enabled: bool | None = None
    default: bool | None = None
