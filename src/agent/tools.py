"""The assistant agent: one pydantic-ai `Agent`, Bob's, its toolsets, its
skills and its instructions.

`TOOLSETS` maps every `TOOLSET_NAMES` entry (the names `agents/bob.md`'s
`tools:` and a skill's `allowed-tools` list) to its toolset. `core` holds the
session report tools (`read_report`, `save_report`, `edit_report`), which need
no project or exec gate. Two are
filtered views of a shared toolset: `analyse` is the run tools' results
analyst alone, `figure` the scripted chart-of-your-own tools (the playground's,
no static images); a view yields to its full toolset once both are in
effect. `study` holds the study skill's own tools: `show_assumptions` charts
the workflow's cost config and needs an exec config and a project, and the
two that hand a run's outputs to the app, `promote_network` and
`attach_figure`, wait for post-oracle on top of that.

`_visible` is the one gate every toolset is wrapped in: a tool shows only
while the turn has not halted and Bob's config or a skill in effect
(`agent.skill_tools.toolsets_in_effect`) names its toolset; per-tool
`prepare` hooks (stage, project, exec, knowledge) stay on top of it. The
model loads a skill with `load_skill` (`agent.skill_tools`, behind a
halt-only gate) and its tools show from the next step on. The instructions
are `agent.prompt.compose`, re-read on every request, so a skill loaded
mid-turn widens that same turn.
"""

import logging
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, WrapperToolset

from agent.artifact_tools import artifact_toolset
from agent.assumptions_planner import show_assumptions_planned
from agent.back_channel import BackChannelRefusal, back_channel
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.context import LOAD_TOOL_NAME, TOOLSET_NAMES, TREE
from agent.deps import TurnDeps
from agent.errors import ErrorCode
from agent.figure_tools import attach_figure_impl, figure_toolset
from agent.network_tools import network_toolset
from agent.plot_tools import plot_toolset
from agent.project_tools import project_toolset, workspace_enabled
from agent.prompt import compose, monitor_notice
from agent.run_tools import run_toolset
from agent.runner_tools import runner_toolset
from agent.runs_tools import runs_toolset
from agent.scope_tools import scope_toolset
from agent.skill_tools import skill_toolset, toolsets_in_effect
from agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    toolset_tool_names,
    verify_registry,
)
from agent.toymodel_tools import toy_toolset
from agent.workdir import promote_network_impl

logger = logging.getLogger(__name__)

__all__ = ["TOOLSETS", "TOOL_CALL_BUDGET", "agent", "monitor_notice"]

# Per-turn ceiling on tool calls (loop.py wires this into UsageLimits), a
# backstop against a model stuck re-calling tools instead of ending its turn.
TOOL_CALL_BUDGET = 25

study_toolset: FunctionToolset[TurnDeps] = FunctionToolset()
core_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_OWN_FIGURES = frozenset({"create_figure", "regenerate_figure"})


async def _analyse_only(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the run tools, the results analyst alone."""
    return tool_def.name == "analyse_results"


async def _own_figures(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the figure tools, the scripted chart-of-your-own paths, no static images."""
    return tool_def.name in _OWN_FIGURES


# Toolset name (agents/*.md's own `tools:` list) -> the toolset object.
# Keyed by `TOOLSET_NAMES`, checked below at import time.
TOOLSETS: dict[str, AbstractToolset[TurnDeps]] = {
    "core": core_toolset,
    "scope": scope_toolset,
    "run": run_toolset,
    "analyse": run_toolset.filtered(_analyse_only),
    "network": network_toolset,
    "artifact": artifact_toolset,
    "bundle": bundle_toolset,
    "runner": runner_toolset,
    "check": check_toolset,
    "project": project_toolset,
    "runs": runs_toolset,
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


@core_toolset.tool
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the session's bound report, its markdown and the `updated_at`
    token save_report needs to save over it, or {"error": "No report yet"}
    before the session's first save.
    """
    try:
        return await back_channel(ctx.deps, "GET", "/reports", refusals=True)
    except BackChannelRefusal as e:
        if e.status == HTTPStatus.NOT_FOUND:
            return {"error": "No report yet"}
        return {"error": e.detail}


@core_toolset.tool
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Save the session's whole report, replacing its markdown.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token, once the report already exists, returns
    {"error": ..., "current": {...}} instead of overwriting it -- merge your
    change into `current["markdown"]` and retry with `current["updated_at"]`.

    Code the reader should be able to rerun goes in a ```{python} cell, since
    a plain ```python fence only displays code. A cell's output comes from the
    reader running the report, so never paste output into the markdown. A cell
    loads a network as `pypsa.Network(networks["<name>"])`, never by path.
    """
    try:
        return await back_channel(
            ctx.deps,
            "POST",
            "/reports",
            json={"markdown": markdown, "updated_at": updated_at},
            refusals=True,
        )
    except BackChannelRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["current"]}
        return {"error": e.detail}


@core_toolset.tool
async def edit_report(
    ctx: RunContext[TurnDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one snippet of the session's report with another.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` starts an empty report (or a session's first one) with
    `new_string`. A ```{python} cell loads a network as
    `pypsa.Network(networks["<name>"])`, never by path.
    """
    try:
        return await back_channel(
            ctx.deps,
            "POST",
            "/reports/edit",
            json={"old_string": old_string, "new_string": new_string},
            refusals=True,
        )
    except BackChannelRefusal as e:
        return {"error": e.detail}


def _underlying(toolset: AbstractToolset[TurnDeps]) -> AbstractToolset[TurnDeps]:
    """The toolset a `WrapperToolset` chain (a `.filtered()` view) wraps."""
    while isinstance(toolset, WrapperToolset):
        toolset = toolset.wrapped
    return toolset


verify_registry(TREE, REGISTRY, DELEGATING_TOOL_NAMES)


def _every_tool_name() -> set[str]:
    names: set[str] = set()
    for toolset in TOOLSETS.values():
        names |= toolset_tool_names(toolset)
    return names


if LOAD_TOOL_NAME in _every_tool_name():
    msg = f"a toolset tool is named {LOAD_TOOL_NAME!r}, the skill loader's name"
    raise RuntimeError(msg)

# Two views of one toolset on the same agent would offer a tool twice.
_inner = [id(_underlying(TOOLSETS[name])) for name in TREE.default.tools]
if len(_inner) != len(set(_inner)):
    msg = f"agent {TREE.default.name!r} lists two views of one toolset"
    raise RuntimeError(msg)


def offered_toolsets(deps: TurnDeps) -> set[str]:
    """The toolsets in effect, a filtered view dropped once its full toolset
    is among them."""
    names = toolsets_in_effect(deps)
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

    True while the turn has not halted and `name` is among the toolsets in
    effect: the primary's own plus those of every loaded skill.
    """

    async def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return ctx.deps.halt is None and name in offered_toolsets(ctx.deps)

    return visible


async def _not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """The halt-only gate the skill loader is wrapped in."""
    del tool_def
    return ctx.deps.halt is None


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=None,
    toolsets=[
        *(ts.filtered(_visible(name)) for name, ts in TOOLSETS.items()),
        skill_toolset.filtered(_not_halted),
    ],
)


@agent.instructions
def instructions(ctx: RunContext[TurnDeps]) -> str:
    """The turn's whole instruction text, block by block (`agent.prompt`)."""
    return compose(ctx.deps)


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
