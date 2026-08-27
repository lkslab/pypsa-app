"""Whether the assistant is usable, and which models it may run.

Config resolves per-user, then global, then env. Local mode reads the store so
a user can turn the assistant on from the UI; server mode lets each user set
their own config over the env default.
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
    models = config.models if config is not None else []
    if settings.is_local:
        # A configured store with no usable model reads as disabled, so no turn
        # can reach an empty model list and hang the stream.
        enabled = agent_deps_installed() and config is not None and bool(models)
        return AgentCapability(enabled=enabled, models=models)
    # Server: a per-user config enables and overrides; otherwise the env default.
    if config is not None and models:
        return AgentCapability(enabled=True, models=models)
    return AgentCapability(
        enabled=settings.agent_enabled, models=settings.resolved_agent_models
    )
