"""The skills the assistant loads itself, and which are in effect for a request.

The context tree ships two (`skills/<name>/SKILL.md`): `study`, the guided
study of the user's own case, and `playground`, teaching on toy models. The
model loads one with pydantic-ai's `load_capability` tool; its body arrives
as that tool's return and its `allowed-tools` toolsets show from then on.
There is no mode to switch: Bob's own text and tools stay, the skill widens
them.

A skill is in effect for a request when the backend says so at turn start,
`TurnDeps.skills` (read off the session's own history and state by
`services/agent/skill_state.py`, which also closes a study once its run is
imported), or when the model loaded it earlier in this very run: a
`load_capability` call among the run's new messages, past the
`TurnDeps.history_len` messages of replayed history.
"""

from collections.abc import Sequence

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart

from agent.context import LOAD_TOOL_NAME, TREE
from agent.deps import TurnDeps

STUDY_SKILL = "study"
PLAYGROUND_SKILL = "playground"

SKILL_NAMES: frozenset[str] = frozenset(spec.name for spec in TREE.skills)

if {STUDY_SKILL, PLAYGROUND_SKILL} - SKILL_NAMES:
    msg = f"the context tree lacks a skill the code names: {sorted(SKILL_NAMES)}"
    raise RuntimeError(msg)


def loaded_in(messages: Sequence[ModelMessage]) -> set[str]:
    """Every known skill a `load_capability` call in `messages` names."""
    loaded: set[str] = set()
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        for part in message.parts:
            if isinstance(part, ToolCallPart) and part.tool_name == LOAD_TOOL_NAME:
                name = part.args_as_dict().get("id")
                if isinstance(name, str) and name in SKILL_NAMES:
                    loaded.add(name)
    return loaded


def active_skills(
    deps: TurnDeps, messages: Sequence[ModelMessage] = ()
) -> frozenset[str]:
    """The skills in effect: the backend's at turn start plus this run's loads."""
    return frozenset(deps.skills) | loaded_in(messages[deps.history_len :])
