"""Instance-wide assistant connection and curated-model schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from pypsa_app.backend.schemas.json_value import JsonValue

# Mirrors `settings.Control`, which schemas may not import. mypy checks the match.
Control = Literal[
    "boolean", "integer", "number", "string", "enumeration", "list", "json", "secret"
]


class AgentLLMSettingsResponse(BaseModel):
    base_url: str
    # Whether a key resolves (saved or env), never the key itself.
    has_api_key: bool
    # True when a connection resolves and at least one model is allowed.
    configured: bool


class AgentLLMSettingsUpdate(BaseModel):
    # An omitted field stays unchanged, a null or blank field clears that
    # override back to the env default.
    base_url: str | None = None
    api_key: str | None = None


class AgentConnectionTestRequest(BaseModel):
    # A blank or missing field falls back to the saved (or env) value.
    base_url: str | None = None
    api_key: str | None = None


class AgentConnectionTestResult(BaseModel):
    outcome: Literal["unreachable", "key_rejected", "ok"]
    model_count: int | None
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


class SettingField(BaseModel):
    """One instance setting as the settings page renders it."""

    name: str
    label: str
    env_var: str
    category: str
    description: str
    control: Control
    options: list[str] | None
    nullable: bool
    editable: Literal["boot", "restart", "live"]
    scope: Literal["both", "server", "local"]
    source: Literal["default", "env", "override"]
    # Always null for a secret, whose only signal is `is_set`.
    value: JsonValue | None
    default: JsonValue | None
    is_set: bool
    # Pinned by the environment, or read only at boot.
    locked: bool
    pending_restart: bool


class InstanceSettingsResponse(BaseModel):
    categories: list[str]
    fields: list[SettingField]


class SettingWrite(BaseModel):
    # A null value clears the override, like the reset route.
    value: JsonValue
