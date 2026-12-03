"""Resolve the instance's chat connection and serve the settings page.

The key and base URL are settings fields, written through the settings service.
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.schemas.settings import (
    AgentConnectionTestRequest,
    AgentConnectionTestResult,
    AgentLLMSaveResponse,
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
    AgentModelsResponse,
    AgentModelUpdate,
)
from pypsa_app.backend.schemas.version import AgentState
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.llm import catalogue, probe
from pypsa_app.backend.services.llm.probe import Connection
from pypsa_app.backend.settings import field_source, settings


def _resolved_base_url() -> str:
    return settings.agent_llm_base_url


def _resolved_api_key() -> str | None:
    return settings.agent_llm_api_key


def resolve_connection(db: Session) -> Connection | None:  # noqa: ARG001
    """The connection a turn or a fetch would use, or None when unconfigured.

    A key, or a base URL set by an override or the environment (a keyless local
    endpoint), counts as configured.
    """
    api_key = _resolved_api_key()
    if api_key is None and field_source("agent_llm_base_url") == "default":
        return None
    return Connection(base_url=_resolved_base_url(), api_key=api_key)


def connection_settings(db: Session) -> tuple[str, bool, bool]:
    """(base_url, has_api_key, configured) for the settings GET response."""
    base_url = _resolved_base_url()
    has_api_key = _resolved_api_key() is not None
    configured = bool(catalogue.allowed_models(db))
    return base_url, has_api_key, configured


def save_connection(db: Session, updates: dict[str, str | None], *, actor: str) -> None:
    """Apply the given overrides, leaving keys absent from `updates` untouched.

    A None or blank value clears the override back to the default. A changed base
    URL drops every curated model and the stored bootstrap refusal, inside the
    write's own commit.
    """
    edits: dict[str, str | None] = {}
    for field, name in (
        ("base_url", "agent_llm_base_url"),
        ("api_key", "agent_llm_api_key"),
    ):
        if field in updates:
            value = updates[field]
            edits[name] = value.strip() if value and value.strip() else None
    if edits:
        runtime_settings.write(db, edits, actor=actor)


def connection_under_test(
    db: Session,  # noqa: ARG001
    base_url: str | None,
    api_key: str | None,
) -> Connection:
    """The chat connection a test button names, blank fields using the saved values."""
    url = base_url.strip() if base_url and base_url.strip() else None
    key = api_key.strip() if api_key and api_key.strip() else None
    return Connection(
        base_url=url if url is not None else _resolved_base_url(),
        api_key=key if key is not None else _resolved_api_key(),
    )


def save_and_test(
    db: Session, updates: dict[str, str | None], *, actor: str
) -> AgentConnectionTestResult | None:
    """Save the overrides, then sync and test the resolved connection with one fetch. A
    refused probe never fails the save."""
    save_connection(db, updates, actor=actor)
    connection = resolve_connection(db)
    if connection is None:
        return None
    fetch = probe.list_endpoint_models(connection)
    catalogue.sync(db, connection, fetch=fetch)
    return probe.connection_test_result(*fetch, connection.api_key)


def sync_on_boot(db: Session) -> None:
    """Seed an empty catalogue from the resolved connection, so an env-configured
    instance is ready without an admin opening the models page. No-op otherwise."""
    if db.query(AgentModel).first() is not None:
        return
    connection = resolve_connection(db)
    if connection is None:
        return
    catalogue.sync(db, connection)


@dataclass
class AgentCapability:
    state: AgentState
    models: list[str]


def agent_capability(db: Session) -> AgentCapability:
    """The assistant's state and allowed models for this instance, from rows only.

    `unconfigured` means no usable model exists, `ready` means a turn can start.
    """
    models = catalogue.allowed_models(db)
    state: AgentState = "ready" if models else "unconfigured"
    return AgentCapability(state=state, models=models)


def llm_settings(db: Session) -> AgentLLMSettingsResponse:
    """The resolved connection, carrying whether a key is set but never a key."""
    base_url, has_api_key, configured = connection_settings(db)
    return AgentLLMSettingsResponse(
        base_url=base_url,
        has_api_key=has_api_key,
        configured=configured,
    )


def save_llm_settings(
    db: Session, body: AgentLLMSettingsUpdate, *, actor: str
) -> AgentLLMSaveResponse:
    """Apply the update, then report the resolved connection and the test outcome."""
    tested = save_and_test(db, body.model_dump(exclude_unset=True), actor=actor)
    return AgentLLMSaveResponse(**llm_settings(db).model_dump(), test=tested)


def test_llm_connection(
    db: Session, body: AgentConnectionTestRequest
) -> AgentConnectionTestResult:
    """Test a connection without saving it. Blank fields use the saved values."""
    return probe.test_connection(connection_under_test(db, body.base_url, body.api_key))


def agent_models(db: Session, *, refresh: bool) -> AgentModelsResponse:
    """The curated rows, merged with the endpoint's catalogue on `refresh`."""
    return catalogue.list_models(db, resolve_connection(db), refresh=refresh)


def update_agent_model(db: Session, body: AgentModelUpdate) -> AgentModelsResponse:
    """Enable, disable or star one model."""
    return catalogue.update_model(
        db,
        resolve_connection(db),
        body.id,
        enabled=body.enabled,
        default=body.default,
    )
