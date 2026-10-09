"""The one eager backend-to-agent import surface.

`pypsa_app.backend` imports the agent package eagerly through this module,
bar the sanctioned edges the `backend-imports-agent-via-contract` contract in
pyproject.toml (rendered in docs/architecture.md) lists as ignores.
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
