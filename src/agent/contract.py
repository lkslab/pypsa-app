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
from agent.skills import (
    PLAYGROUND_SKILL,
    STUDY_SKILL,
    is_known_skill,
    is_transition,
    skill_targets,
)
from agent.study_types import PLAYGROUND as PLAYGROUND_TILE
from agent.study_types import is_known_study_type
from agent.subagents import DEPTH_CAP

__all__ = [
    "DEPTH_CAP",
    "PLAYGROUND_SKILL",
    "PLAYGROUND_TILE",
    "STUDY_SKILL",
    "ToolSpec",
    "TurnRequest",
    "is_known_skill",
    "is_known_study_type",
    "is_transition",
    "skill_targets",
]
