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

from dataclasses import dataclass

from agent.context import TREE
from agent.inventory import ToolSpec
from agent.schemas import TurnRequest
from agent.skillset import PLAYGROUND_SKILL, STUDY_SKILL
from agent.study_types import PLAYGROUND as PLAYGROUND_TILE
from agent.study_types import is_known_study_type
from agent.subagents import DEPTH_CAP

__all__ = [
    "DEPTH_CAP",
    "PLAYGROUND_SKILL",
    "PLAYGROUND_TILE",
    "STUDY_SKILL",
    "AgentOption",
    "ToolSpec",
    "TurnRequest",
    "agent_options",
    "is_known_agent",
    "is_known_study_type",
]


@dataclass(frozen=True)
class AgentOption:
    """One primary agent the user can switch a session to."""

    name: str
    description: str
    default: bool


def is_known_agent(name: str) -> bool:
    """Whether `name` names a primary agent in the packaged context tree."""
    return any(spec.name == name for spec in TREE.primaries())


def agent_options() -> list[AgentOption]:
    """Every primary agent, in file-name order."""
    return [
        AgentOption(name=spec.name, description=spec.description, default=spec.default)
        for spec in TREE.primaries()
    ]
