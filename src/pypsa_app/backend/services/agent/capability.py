"""Whether the assistant is usable, and which models it may run.

The connection and its curated model set are instance-wide (`services/agent/
llm.py`), not per-user. Server mode also requires the agent service
infrastructure before any LLM config counts. Whether its tool calls can
execute is a separate question, `Settings.exec_active`.
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from pypsa_app.backend.schemas.version import AgentState
from pypsa_app.backend.services.agent.llm import allowed_models
from pypsa_app.backend.settings import settings


@dataclass
class AgentCapability:
    state: AgentState
    models: list[str]


def agent_capability(db: Session) -> AgentCapability:
    """The assistant's state and allowed models for this instance.

    `unavailable` means the instance has no agent service (server mode only,
    local always spawns its own). `unconfigured` means the service
    exists but no usable model does. `ready` means a turn can start.
    """
    if not settings.agent_enabled:
        return AgentCapability(state="unavailable", models=[])
    models = allowed_models(db)
    state: AgentState = "ready" if models else "unconfigured"
    return AgentCapability(state=state, models=models)
