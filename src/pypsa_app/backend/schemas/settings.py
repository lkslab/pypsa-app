"""Instance-wide assistant connection and curated-model schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class AgentLLMSettingsResponse(BaseModel):
    base_url: str
    # Whether a key resolves (saved or env), never the key itself.
    has_api_key: bool
    # True when a connection resolves and at least one model is allowed.
    configured: bool
    decision_url: str | None
    # Its own key only, never the chat key it may inherit.
    has_decision_api_key: bool
    # The model id assigned to the decision role, None while unset.
    decision_model: str | None


class AgentLLMSettingsUpdate(BaseModel):
    # An omitted field stays unchanged, a null or blank field clears that
    # override back to the env default.
    base_url: str | None = None
    api_key: str | None = None
    decision_url: str | None = None
    decision_api_key: str | None = None
    # Not validated against the endpoint's model list.
    decision_model: str | None = None


class AgentConnectionTestRequest(BaseModel):
    # A blank or missing field falls back to the saved (or env) value.
    base_url: str | None = None
    api_key: str | None = None


class AgentConnectionTestResult(BaseModel):
    outcome: Literal["unreachable", "key_rejected", "ok"]
    model_count: int | None
    status_code: int | None
    message: str | None


class AgentDecisionTestRequest(BaseModel):
    # A blank or missing field falls back to the saved (or env) value.
    decision_url: str | None = None
    decision_api_key: str | None = None
    decision_model: str | None = None


class AgentDecisionTestResult(BaseModel):
    outcome: Literal["ok", "unreachable", "key_rejected", "unparseable"]
    status_code: int | None
    message: str | None


class AgentLLMSaveResponse(AgentLLMSettingsResponse):
    # The post-save connection test, None while no connection resolves.
    test: AgentConnectionTestResult | None


class AgentModelEntry(BaseModel):
    id: str
    context_length: int | None
    enabled: bool
    default: bool
    # False on an enabled row the endpoint's model list does not return.
    available: bool
    probe_status: Literal["ok", "refused"] | None
    probe_message: str | None
    probe_checked_at: datetime | None


class AgentBootstrapRefusal(BaseModel):
    message: str
    checked_at: datetime


class AgentModelsResponse(BaseModel):
    models: list[AgentModelEntry]
    # Set while the first-contact probe was refused and no default exists.
    bootstrap_refusal: AgentBootstrapRefusal | None
    error: str | None


class AgentModelUpdate(BaseModel):
    # The id travels in the body, since provider ids contain slashes.
    id: str
    enabled: bool | None = None
    default: bool | None = None
