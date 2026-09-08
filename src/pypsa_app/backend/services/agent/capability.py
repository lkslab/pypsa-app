"""Whether the assistant is usable, and which models it may run.

Config resolves per-user, then global, then env. Local mode reads the store so
a user can turn the assistant on from the UI. Server mode also requires the
agent service infrastructure before any LLM config counts.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from pypsa_app.backend.schemas.version import AgentState
from pypsa_app.backend.services.runtime_settings import agent_llm_config
from pypsa_app.backend.settings import settings


@dataclass
class AgentCapability:
    state: AgentState
    models: list[str]


def agent_capability(db: Session, user_id: UUID | None = None) -> AgentCapability:
    """The assistant's state and allowed models for this user and mode.

    `unavailable` means the instance has no agent service (server mode only,
    local can always run in process). `unconfigured` means the service exists
    but no usable LLM config does. `ready` means a turn can start.
    """
    config = agent_llm_config(db, user_id)
    if not settings.is_local and not settings.agent_enabled:
        # The env model list is still reported, so the settings UI can show
        # what the instance offers.
        return AgentCapability(
            state="unavailable", models=settings.resolved_agent_models
        )
    # A configured store with no usable model reads as unconfigured, so no
    # turn can reach an empty model list and hang the stream.
    state: AgentState = (
        "unconfigured" if config is None or not config.models else "ready"
    )
    if settings.is_local:
        models = config.models if config is not None else []
    else:
        models = config.models if config is not None else settings.resolved_agent_models
    return AgentCapability(state=state, models=models)
