"""The skill names both sides agree on.

`agent.context` checks the packaged context tree against `SKILL_NAMES` at
import, so the backend can validate a session's skills without loading the tree.
"""

from __future__ import annotations

# The model-facing skill loader's tool name. A skill cannot be named this.
LOAD_TOOL_NAME = "load_skill"
STUDY_SKILL = "study"
PLAYGROUND_SKILL = "playground"
SKILL_NAMES: frozenset[str] = frozenset({STUDY_SKILL, PLAYGROUND_SKILL})
