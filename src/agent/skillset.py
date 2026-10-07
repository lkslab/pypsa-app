"""The skills the code names.

The context tree ships two (`skills/<name>/SKILL.md`): `study`, the guided
study of the user's own case, and `playground`, teaching on toy models. The
model loads one with `load_skill` (`agent.skill_tools`), which adds it to
`TurnDeps.skills`; the backend seeds that set at turn start from the session's
recorded skills (`AgentSession.skills`). There is no mode to switch: Bob's own text
and tools stay, the skill widens them.
"""

from agent.context import STUDY_SKILL, TREE

PLAYGROUND_SKILL = "playground"

__all__ = ["PLAYGROUND_SKILL", "STUDY_SKILL"]

if {STUDY_SKILL, PLAYGROUND_SKILL} - TREE.skill_names:
    msg = f"the context tree lacks a skill the code names: {sorted(TREE.skill_names)}"
    raise RuntimeError(msg)
