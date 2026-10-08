"""The one eager backend-to-agent import surface.

`pypsa_app.backend` imports the agent package eagerly only through this
module; the `backend-imports-agent-via-contract` contract in pyproject.toml
(rendered in docs/architecture.md) enforces it, and this module is what makes
it true.
"""

from __future__ import annotations

from agent.context import LOAD_TOOL_NAME, STUDY_SKILL, TREE
from agent.errors import ErrorCode
from agent.schemas import ModelConfig, TurnRequest, role_config

__all__ = [
    "LOAD_TOOL_NAME",
    "STUDY_SKILL",
    "ErrorCode",
    "ModelConfig",
    "TurnRequest",
    "role_config",
    "skill_names",
]

if STUDY_SKILL not in TREE.skill_names:
    _msg = f"the context tree has no skill named {STUDY_SKILL!r}"
    raise RuntimeError(_msg)


def skill_names() -> frozenset[str]:
    """The name of every skill in the packaged context tree."""
    return TREE.skill_names
