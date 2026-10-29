"""The assistant agent: the tool families, each behind its own `available` gate.

Every family module exports `toolset` and `available`, and `FAMILIES` lists them.
"""

from collections.abc import Callable
from types import ModuleType

from pydantic_ai import Agent, RunContext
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
    diagnostician as _diagnostician,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.instructions import INSTRUCTIONS
from pypsa_app.backend.agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    verify_registry,
)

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


_check_tool_names_are_unique()
verify_registry(TREE, REGISTRY, DELEGATING_TOOL_NAMES)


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


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        CombinedToolset(
            [f.toolset.filtered(gate(f.available)) for f in FAMILIES]
        ).filtered(not_halted)
    ],
)
