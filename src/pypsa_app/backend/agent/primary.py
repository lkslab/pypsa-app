"""The assistant agent: the tool families, each behind its own `available` gate.

Every family module exports `toolset`, `available` and `instructions`, and
`FAMILIES` lists them.
"""

from collections.abc import Callable
from types import ModuleType

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import Hooks
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import CombinedToolset

from pypsa_app.backend.agent import (
    backends_tools,
    charts_tools,
    exec_tools,
    knowledge_tools,
    networks_tools,
    policy_tools,
    reports_tools,
    runs_tools,
    skills_tools,
    study_tools,
    subagents,
)
from pypsa_app.backend.agent import (
    bundle_reviewer as _bundle_reviewer,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent import (
    diagnostician as _diagnostician,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.instructions import (
    backends_instructions,
    halt_instructions,
    model_context_instructions,
    monitor_instructions,
    primary_instructions,
    project_instructions,
    skill_instructions,
    study_instructions,
    view_instructions,
)
from pypsa_app.backend.agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    verify_registry,
)
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.questions import AskPart

# Per-turn ceiling on tool calls, wired into UsageLimits by loop.py.
TOOL_CALL_BUDGET = 25

FAMILIES: tuple[ModuleType, ...] = (
    exec_tools,
    runs_tools,
    reports_tools,
    charts_tools,
    networks_tools,
    knowledge_tools,
    policy_tools,
    backends_tools,
    study_tools,
    skills_tools,
    subagents,
)


def _check_tool_names_are_unique() -> None:
    seen: dict[str, str] = {}
    for family in FAMILIES:
        for name in family.toolset.tools:
            if name in seen:
                msg = (
                    f"tool {name!r} is in both {seen[name]!r} and {family.toolset.id!r}"
                )
                raise RuntimeError(msg)
            seen[name] = family.toolset.id


def _check_family_texts() -> None:
    """Every family has a text file and every text file a family."""
    ids = {f.toolset.id for f in FAMILIES}
    if ids == TREE.family_ids:
        return
    msg = (
        "the families differ from the context tree's families/: "
        f"families without a file {sorted(ids - TREE.family_ids)}, "
        f"files without a family {sorted(TREE.family_ids - ids)}"
    )
    raise RuntimeError(msg)


_check_tool_names_are_unique()
_check_family_texts()
verify_registry(TREE, REGISTRY, DELEGATING_TOOL_NAMES)

# Stable parts first so the prompt prefix caches: the primary text, each
# family's text and the knowledge card index, fixed for the session's model,
# then what varies by session and turn.
INSTRUCTIONS: list[Callable[[RunContext[TurnDeps]], str | None]] = [
    primary_instructions,
    *(f.instructions for f in FAMILIES),
    knowledge_tools.index_instructions,
    model_context_instructions,
    skill_instructions,
    project_instructions,
    study_instructions,
    backends_instructions,
    monitor_instructions,
    view_instructions,
    halt_instructions,
]


def gate(
    available: Gate,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], bool]:
    """A toolset filter showing the tools while `available` holds for the turn."""

    def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return available(ctx.deps)

    return visible


def not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """False once a tool has halted the turn, which strips every tool."""
    del tool_def
    return ctx.deps.halt is None


hooks: Hooks[TurnDeps] = Hooks()


@hooks.on.prepare_output_tools
async def offer_ask(
    ctx: RunContext[TurnDeps], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    """`ask` shows only while the study skill is loaded and the turn is not halted."""
    if study_tools.available(ctx.deps) and ctx.deps.halt is None:
        return tool_defs
    return [t for t in tool_defs if t.name != "ask"]


agent: Agent[TurnDeps, str | AskPart] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    output_type=[str, study_tools.ASK_OUTPUT],
    capabilities=[hooks],
    toolsets=[
        CombinedToolset(
            [f.toolset.filtered(gate(f.available)) for f in FAMILIES]
        ).filtered(not_halted)
    ],
)
