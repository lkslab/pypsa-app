"""The one eager backend-to-agent import surface.

`pypsa_app.backend` may import from the agent package eagerly (at module
scope) only through this module. Everything else is either a lazy
in-function import (`services/agent/client.py`'s local-mode transport) or one
of referee/citations.py's two sanctioned edges, which resolve citations
through the same knowledge loaders and policy registry as retrieval.
`[tool.importlinter]`'s `backend-imports-agent-via-contract` contract in
pyproject.toml enforces this, and this module is what makes it true.
"""

from __future__ import annotations

from agent.inventory import ToolSpec
from agent.schemas import TurnRequest
from agent.study_types import PLAYGROUND as PLAYGROUND_TILE
from agent.study_types import is_known_study_type
from agent.subagents import DEPTH_CAP
from agent.switching import (
    DEFAULT_AGENT,
    PLAYGROUND_AGENT,
    STUDY_AGENT,
    AgentOption,
    agent_options,
    agent_targets,
    is_known_agent,
    is_switch,
    stored_agent,
)

__all__ = [
    "DEFAULT_AGENT",
    "DEPTH_CAP",
    "PLAYGROUND_AGENT",
    "PLAYGROUND_TILE",
    "STUDY_AGENT",
    "AgentOption",
    "ToolSpec",
    "TurnRequest",
    "agent_options",
    "agent_targets",
    "is_known_agent",
    "is_known_study_type",
    "is_switch",
    "stored_agent",
]
