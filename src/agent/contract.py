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

from agent.context import LOAD_TOOL_NAME, TREE
from agent.errors import ErrorCode
from agent.inventory import ToolSpec
from agent.schemas import ModelConfig, TurnRequest, role_config
from agent.skillset import PLAYGROUND_SKILL, STUDY_SKILL
from agent.study_types import PLAYGROUND as PLAYGROUND_TILE
from agent.study_types import is_known_study_type

__all__ = [
    "LOAD_TOOL_NAME",
    "PLAYGROUND_SKILL",
    "PLAYGROUND_TILE",
    "STUDY_SKILL",
    "ErrorCode",
    "ModelConfig",
    "ToolSpec",
    "TurnRequest",
    "is_known_study_type",
    "role_config",
    "skill_names",
]


def skill_names() -> frozenset[str]:
    """The name of every skill in the packaged context tree."""
    return TREE.skill_names
