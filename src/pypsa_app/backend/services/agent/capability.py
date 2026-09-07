"""Whether the assistant is usable, and which models it may run.

Config resolves per-user, then global, then env. Local mode reads the store so
a user can turn the assistant on from the UI; server mode requires the
service precondition plus a usable provider (an env key, a per-user key, or a
stored base-url override) with a non-empty model list.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from pypsa_app.backend.services.runtime_settings import agent_llm_config
from pypsa_app.backend.settings import agent_deps_installed, settings


@dataclass
class AgentCapability:
    enabled: bool
    models: list[str]


def agent_capability(db: Session, user_id: UUID | None = None) -> AgentCapability:
    """The assistant's enablement and allowed models for this user and mode."""
    config = agent_llm_config(db, user_id)
    if settings.is_local:
        models = config.models if config is not None else []
        # A configured store with no usable model reads as disabled, so no turn
        # can reach an empty model list and hang the stream.
        enabled = agent_deps_installed() and config is not None and bool(models)
        return AgentCapability(enabled=enabled, models=models)
    # Server: agent_enabled (service url + secret) is a precondition, since
    # without it the router is not mounted. On top of that, a usable provider
    # (env key, per-user key, or stored base-url override) with a non-empty
    # model list is required to enable; the env list is still reported for
    # display so the settings UI can show what the instance offers.
    models = config.models if config is not None else settings.resolved_agent_models
    enabled = settings.agent_enabled and config is not None and bool(config.models)
    return AgentCapability(enabled=enabled, models=models)
