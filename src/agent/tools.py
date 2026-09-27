"""The assistant agent: one pydantic-ai `Agent`, Bob's, its toolsets, its
skills and its instructions.

`TOOLSETS` maps every `TOOLSET_NAMES` entry (the names `agents/bob.md`'s
`tools:` and a skill's `allowed-tools` list) to its toolset. Two are
filtered views of a shared toolset: `analyse` is the run tools' results
analyst alone (Bob's own: the diagnostician prepares a fix only the study
submits), `figure` the scripted chart-of-your-own tools (the playground's,
no static images); a view yields to its full toolset once both are in
effect. `study` holds the study skill's own tools: `show_assumptions` charts
the workflow's cost config and needs an exec config and a project, and the
two that hand a run's outputs to the app, `promote_network` and
`attach_figure`, wait for post-oracle on top of that.

`_visible` is the one gate every toolset is wrapped in: a tool shows only
while the turn has not halted and Bob's config or a skill in effect
(`agent.skillset`) names its toolset; per-tool `prepare` hooks (stage,
project, exec, knowledge) stay on top of it. The skills themselves are
pydantic-ai deferred capabilities (`agent.context.skill_capabilities`), so
the model loads one with `load_capability` and its tools show from the next
step on. The instructions are `agent.prompt.compose`, re-read on every
request, so a skill loaded mid-turn widens that same turn.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import (
    AbstractCapability,
    CapabilityOrdering,
    Instrumentation,
)
from pydantic_ai.capabilities._deferred_capability_loader import (
    DeferredCapabilityLoader,
)
from pydantic_ai.messages import ModelMessage
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, WrapperToolset

from agent.artifact_tools import artifact_toolset
from agent.assumptions_planner import show_assumptions_planned
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.context import LOAD_TOOL_NAME, TOOLSET_NAMES, TREE, skill_capabilities
from agent.deps import TurnDeps
from agent.figure_tools import attach_figure_impl, figure_toolset
from agent.findings_tools import findings_toolset
from agent.network_tools import network_toolset
from agent.plot_tools import plot_toolset
from agent.project_tools import project_toolset, workspace_enabled
from agent.prompt import compose, monitor_notice
from agent.run_tools import run_toolset
from agent.runner_tools import runner_toolset
from agent.scope_tools import scope_toolset
from agent.skillset import active_skills
from agent.subagents import dispatch_toolset
from agent.toymodel_tools import toy_toolset
from agent.workdir import promote_network_impl

logger = logging.getLogger(__name__)

__all__ = ["TOOLSETS", "TOOL_CALL_BUDGET", "agent", "monitor_notice"]

# Per-turn ceiling on tool calls (loop.py wires this into UsageLimits), a
# backstop against a model stuck re-calling tools instead of ending its turn.
TOOL_CALL_BUDGET = 25

study_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_OWN_FIGURES = frozenset({"create_figure", "regenerate_figure"})


async def _analyse_only(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the run tools, Bob dispatches the results analyst only: the
    diagnostician edits the checkout for a fix Bob cannot submit."""
    return tool_def.name == "analyse_results"


async def _own_figures(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the figure tools, the scripted chart-of-your-own paths, no static images."""
    return tool_def.name in _OWN_FIGURES


# Toolset name (agents/*.md's own `tools:` list) -> the toolset object.
# Keyed by `TOOLSET_NAMES`, checked below at import time.
TOOLSETS: dict[str, AbstractToolset[TurnDeps]] = {
    "scope": scope_toolset,
    "run": run_toolset,
    "analyse": run_toolset.filtered(_analyse_only),
    "network": network_toolset,
    "artifact": artifact_toolset,
    "bundle": bundle_toolset,
    "runner": runner_toolset,
    "check": check_toolset,
    "findings": findings_toolset,
    "project": project_toolset,
    "dispatch": dispatch_toolset,
    "plot": plot_toolset,
    "toy": toy_toolset,
    "figure": figure_toolset.filtered(_own_figures),
    "study": study_toolset,
}

if TOOLSETS.keys() != TOOLSET_NAMES:
    msg = (
        f"TOOLSETS' keys {sorted(TOOLSETS)} do not match "
        f"TOOLSET_NAMES {sorted(TOOLSET_NAMES)}"
    )
    raise RuntimeError(msg)


def _underlying(toolset: AbstractToolset[TurnDeps]) -> AbstractToolset[TurnDeps]:
    """The toolset a `WrapperToolset` chain (a `.filtered()` view) wraps."""
    while isinstance(toolset, WrapperToolset):
        toolset = toolset.wrapped
    return toolset


def _function_toolset_tool_names(toolset: AbstractToolset[TurnDeps]) -> set[str]:
    """Every tool name a `FunctionToolset`, possibly wrapped, actually holds."""
    inner = _underlying(toolset)
    return set(inner.tools) if isinstance(inner, FunctionToolset) else set()


def _every_tool_name() -> set[str]:
    names: set[str] = set()
    for toolset in TOOLSETS.values():
        names |= _function_toolset_tool_names(toolset)
    return names


if LOAD_TOOL_NAME in _every_tool_name():
    msg = f"a tool is named {LOAD_TOOL_NAME!r}, pydantic-ai's reserved load-tool name"
    raise RuntimeError(msg)

# Two views of one toolset on the same agent would offer a tool twice.
for _spec in TREE.primaries():
    _inner = [id(_underlying(TOOLSETS[name])) for name in _spec.tools]
    if len(_inner) != len(set(_inner)):
        msg = f"agent {_spec.name!r} lists two views of one toolset: {_spec.tools}"
        raise RuntimeError(msg)


def toolsets_in_effect(
    deps: TurnDeps, messages: Sequence[ModelMessage] = ()
) -> set[str]:
    """The toolset names a request offers: Bob's own and those of every skill
    in effect, a filtered view dropped once its full toolset is among them."""
    names = set(TREE.primary(deps.active_agent).tools)
    for skill in active_skills(deps, messages):
        names |= set(TREE.skill(skill).tools)
    full = {id(TOOLSETS[name]) for name in names}
    return {
        name
        for name in names
        if not (
            isinstance(TOOLSETS[name], WrapperToolset)
            and id(_underlying(TOOLSETS[name])) in full
        )
    }


def _visible(
    name: str,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], Awaitable[bool]]:
    """The gate every `TOOLSETS` entry is wrapped in.

    True once a turn has not halted and `name` is among the toolsets in
    effect (`toolsets_in_effect`).
    """

    async def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return ctx.deps.halt is None and name in toolsets_in_effect(
            ctx.deps, ctx.messages
        )

    return visible


async def _not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    del tool_def
    return ctx.deps.halt is None


@dataclass
class _HaltGate(AbstractCapability[TurnDeps]):
    """Every tool is off once a halt fired, `load_capability` included: the
    skills' loader wraps the toolsets from outside, so this gate wraps it."""

    def get_ordering(self) -> CapabilityOrdering | None:
        return CapabilityOrdering(
            position="outermost",
            wraps=[DeferredCapabilityLoader],
            wrapped_by=[Instrumentation],
        )

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[TurnDeps]
    ) -> AbstractToolset[TurnDeps] | None:
        return toolset.filtered(_not_halted)


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=None,
    toolsets=[ts.filtered(_visible(name)) for name, ts in TOOLSETS.items()],
    capabilities=[_HaltGate(), *skill_capabilities(TREE)],
)


@agent.instructions
def instructions(ctx: RunContext[TurnDeps]) -> str:
    """The turn's whole instruction text, block by block (`agent.prompt`)."""
    return compose(ctx.deps, ctx.messages)


async def _exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the run-output tools until post-oracle, on top of the workspace gate.

    A network to promote and figures to attach exist only once a run has
    settled.
    """
    deps = ctx.deps
    active = (
        deps.halt is None
        and deps.exec_config is not None
        and deps.project is not None
        and deps.project.stage == "post-oracle"
    )
    return tool_def if active else None


@study_toolset.tool(prepare=_exec_enabled)
async def promote_network(
    ctx: RunContext[TurnDeps], path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file (.nc, .h5 or .xlsx) into a saved network.

    The path is relative to the project directory. Pass run_id to record the run
    that produced it. Returns the created network's id and name.
    """
    return await promote_network_impl(ctx.deps, path, run_id)


@study_toolset.tool(prepare=workspace_enabled)
async def show_assumptions(
    ctx: RunContext[TurnDeps],
    technologies: list[str] | None = None,
    horizons: list[int] | None = None,
) -> dict[str, Any]:
    """Show the techno-economic assumptions the run will use as a chart.

    The app draws it from the workflow's technology-data costs with the cost
    config applied: investment, storage, fuel cost and efficiency per
    technology and planning year, in sector blocks, shown inline in the
    conversation. Without `technologies` a nested planner picks the rows
    and the blocks from the study framing (the specs, its topic and
    carrier cards) on top of the electricity config's carriers and the
    specs' sectors; pass `technologies` only when the user names them.
    Omit `horizons` for the specs' settled planning_horizons. Returns
    the figure reference, `numbers` per horizon and technology (what to
    quote to the user), `plan` (what was drawn), `notes` (what a plan lost,
    which specs assumptions were ignored) and `planner` (its summary to
    relay, or why it was skipped or failed). A default the user accepts
    needs no specs entry; a changed value goes under the specs'
    assumptions key and the next call draws it, marked.
    """
    return await show_assumptions_planned(
        ctx.deps, technologies, horizons, usage=ctx.usage, parent_id=ctx.tool_call_id
    )


@study_toolset.tool(prepare=_exec_enabled)
async def attach_figure(
    ctx: RunContext[TurnDeps], path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Attach a static image file (`.png` or `.svg`) from the project dir to the chat.

    The path is relative to the project directory. A chart belongs to the
    analysts (`analyse_results` draws the results charts as project figures);
    this tool is for a plain image. Returns the created figure's reference,
    shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption)
