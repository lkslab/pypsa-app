"""The `load_skill` tool and the toolset gate a loaded skill widens.

A skill's `allowed-tools` name toolsets that stay hidden until the skill is in
`TurnDeps.skills`. Every gate in `tools.py` reads `toolsets_in_effect` on each
model request, so a load widens the very next request.
"""

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.context import LOAD_TOOL_NAME, TREE
from agent.deps import TurnDeps

skill_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def toolsets_in_effect(deps: TurnDeps) -> frozenset[str]:
    """The primary's toolsets plus those of every loaded skill."""
    names = set(TREE.default.tools)
    for skill in TREE.skills:
        if skill.name in deps.skills:
            names.update(skill.allowed_tools)
    return frozenset(names)


@skill_toolset.tool(name=LOAD_TOOL_NAME)
async def load_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, str]:
    """Load a skill listed in your instructions. Its method and tools apply
    from your next step and stay in effect on later turns.
    """
    if skill not in TREE.skill_names:
        known = ", ".join(sorted(TREE.skill_names))
        msg = f"No skill named '{skill}'. Known skills: {known}."
        raise ModelRetry(msg)
    if skill in ctx.deps.skills:
        return {"loaded": skill, "note": "already in effect"}
    ctx.deps.skills.add(skill)
    return {"loaded": skill}
