"""The one eager backend-to-agent import surface.

`pypsa_app.backend` may import from the agent package eagerly (at module
scope) only through this module. Everything else is either a lazy
in-function import (`services/agent/client.py`'s local-mode transport) or one
of referee/citations.py's two sanctioned edges, which resolve citations
through the same knowledge loaders and policy registry as retrieval.
`[tool.importlinter]`'s `backend-imports-agent-via-contract` contract in
pyproject.toml is what enforces this; this module is what makes it true.
"""

from __future__ import annotations

from agent.schemas import TurnRequest
from agent.skills import is_known_skill
from agent.subagents import DEPTH_CAP

__all__ = ["DEPTH_CAP", "TurnRequest", "is_known_skill"]
