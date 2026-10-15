"""The skill names both sides agree on.

`agent.context` checks the packaged context tree against `SKILL_NAMES` at
import, so the backend can validate a session's skills without loading the tree.
"""

from __future__ import annotations

from typing import Literal, get_args

# The model-facing skill loader's tool name. A skill cannot be named this.
LOAD_TOOL_NAME = "load_skill"
# One literal per skill, so OpenAPI carries it as an enum.
SkillName = Literal["study", "playground"]
STUDY_SKILL: SkillName = "study"
PLAYGROUND_SKILL: SkillName = "playground"
SKILL_NAMES: frozenset[str] = frozenset(get_args(SkillName))
