"""The skills family: `load_skill`, which adds a skill to the turn's loaded set."""

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="skills")


def available(deps: TurnDeps) -> bool:
    """`load_skill` shows on every turn."""
    del deps
    return True


def instructions(ctx: RunContext[TurnDeps]) -> str:
    """The skills text, then the catalog of every skill.

    Every skill is listed on every request, so the prefix stays stable.
    """
    invoked = ctx.deps.invoked_skills
    lines = [TREE.render("skill-catalog")]
    lines += [
        f"- {skill.name}{' [invoked by the user]' if skill.name in invoked else ''}: "
        f"{skill.description}"
        for skill in TREE.skills
    ]
    return TREE.family("skills") + "\n\n" + "\n".join(lines)


@effects.tool(toolset, touches=frozenset(), name=LOAD_TOOL_NAME)
async def load_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, str | bool]:
    """Load a skill listed in your instructions. Its method and tools apply
    from your next step and stay in effect on later turns.
    """
    if skill not in TREE.skill_names:
        known = ", ".join(sorted(TREE.skill_names))
        msg = f"No skill named '{skill}'. Known skills: {known}."
        raise ModelRetry(msg)
    if skill in ctx.deps.skills:
        return {"loaded": skill, "already": True}
    ctx.deps.skills.add(skill)
    return {"loaded": skill}
