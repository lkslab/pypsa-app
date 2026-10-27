"""The assistant agent: one pydantic-ai `Agent`, Bob's, its toolsets, its
skills and its instructions.

`TOOLSETS` maps every `TOOLSET_NAMES` entry (the names `agents/bob.md`'s
`tools:` and a skill's `allowed-tools` list) to its toolset. `core` holds the
Project report tools (`read_report`, `save_report`, `edit_report`), which need
no project or exec gate. `analyse` is a filtered view of the run toolset,
the results analyst alone; a view yields to its full toolset once both are
in effect. `study` holds the study skill's own tools (a run's output
networks need no handing over: finalize converts them into records in
place), `question` the interview's `ask_user` card.

`_visible` is the one gate every toolset is wrapped in: a tool shows only
while the turn has not halted, no question card is on screen (a card leaves
the `question` toolset alone open, for the batch's remaining cards) and
Bob's config or a skill in effect (`agent.skill_tools.toolsets_in_effect`)
names its toolset; per-tool `prepare` hooks (stage, project, exec,
knowledge) stay on top of it. The model loads a skill with `load_skill`
(`agent.skill_tools`, behind the same open-tools gate) and its tools show
from the next step on. The instructions
are `agent.prompt.compose`, re-read on every request, so a skill loaded
mid-turn widens that same turn.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from http import HTTPStatus
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, WrapperToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.artifact_tools import artifact_toolset
from pypsa_app.backend.agent.bundle_tools import bundle_toolset
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.chart_tools import chart_toolset
from pypsa_app.backend.agent.check_tools import check_toolset
from pypsa_app.backend.agent.context import TOOLSET_NAMES, TREE
from pypsa_app.backend.agent.deps import TurnDeps, tools_open
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.network_tools import network_toolset
from pypsa_app.backend.agent.project_tools import project_toolset
from pypsa_app.backend.agent.prompt import compose, monitor_notice
from pypsa_app.backend.agent.question_tools import question_toolset
from pypsa_app.backend.agent.run_tools import run_toolset
from pypsa_app.backend.agent.runner_tools import runner_toolset
from pypsa_app.backend.agent.runs_tools import DIAGNOSE_TOOL_NAME, runs_toolset
from pypsa_app.backend.agent.scope_tools import scope_toolset
from pypsa_app.backend.agent.skill_tools import skill_toolset, toolsets_in_effect
from pypsa_app.backend.agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    toolset_tool_names,
    verify_registry,
)
from pypsa_app.backend.agent.toymodel_tools import toy_toolset
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME
from pypsa_app.backend.services.agent import turn_actions

logger = logging.getLogger(__name__)

__all__ = ["TOOLSETS", "TOOL_CALL_BUDGET", "agent", "monitor_notice"]

# Per-turn ceiling on tool calls (loop.py wires this into UsageLimits), a
# backstop against a model stuck re-calling tools instead of ending its turn.
TOOL_CALL_BUDGET = 25

study_toolset: FunctionToolset[TurnDeps] = FunctionToolset()
core_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _analyse_only(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the run tools, the results analyst alone."""
    return tool_def.name == "analyse_results"


# The toolset a question card leaves open for the batch's remaining cards.
QUESTION_TOOLSET = "question"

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
    "chart": chart_toolset,
    "toy": toy_toolset,
    "study": study_toolset,
    "question": question_toolset,
}

if TOOLSETS.keys() != TOOLSET_NAMES:
    msg = (
        f"TOOLSETS' keys {sorted(TOOLSETS)} do not match "
        f"TOOLSET_NAMES {sorted(TOOLSET_NAMES)}"
    )
    raise RuntimeError(msg)


def _parse_timestamp(value: str | None) -> datetime | None:
    """A model-supplied ISO `updated_at` token, the refusal a bad one earned."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as e:
        raise CallRefusal(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            f"updated_at is not a valid timestamp: {value!r}",
        ) from e


@effects.tool(core_toolset, touches=frozenset())
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the Project report (one per project, the document the user
    curates), its markdown and the `updated_at` token save_report needs to
    save over it. An empty markdown means nothing was filed yet.
    """
    deps = ctx.deps
    try:
        report = await calls.call(
            deps,
            turn_actions.read_report_action,
            action="read_report",
            write=False,
        )
    except (CallRefusal, CallError) as e:
        return await calls.error_result(deps, e)
    return report.model_dump(mode="json")


@effects.tool(core_toolset, touches=frozenset({"reports", "project-contents"}))
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Save the whole Project report, replacing its markdown.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token, once the report has content, returns
    {"error": ..., "current": {...}} instead of overwriting it -- merge your
    change into `current["markdown"]` and retry with `current["updated_at"]`.

    The markdown keeps the shape `edit_report` describes (`### <headline>`, a
    gist, one chart directive per finding), so prefer `edit_report` for one
    finding and save whole only to reorder or rewrite.

    Code the reader should be able to rerun goes in a ```{python} cell, since
    a plain ```python fence only displays code. A cell's output comes from the
    reader running the report, so never paste output into the markdown. A cell
    loads a network as `pypsa.Network(networks["<path>"])`, never by path.
    """
    deps = ctx.deps
    try:
        expected = _parse_timestamp(updated_at)
        saved = await calls.call(
            deps,
            lambda db, access: turn_actions.save_report_action(
                db, access, expected=expected, markdown=markdown
            ),
            action="save_report",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["current"]}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return saved.model_dump(mode="json")


@effects.tool(core_toolset, touches=frozenset({"reports", "project-contents"}))
async def edit_report(
    ctx: RunContext[TurnDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one snippet of the Project report with another.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` starts an empty report with `new_string`.

    The report is markdown with no `# ` title line. A finding is
    `### <headline>`, a gist of at most two sentences, then one chart
    directive: the `::chart{...}` line a board entry or an analyst's brief
    carries, pasted as is (the whole chart: source, form, networks, query),
    or a `:::row` ... `:::` of two or three, each with width="1/3", "1/2" or
    "2/3"; a row counts as its finding's one chart. Never inline chart data,
    a table posed as a chart or an image embed; the title, subtitle, caption
    and credit attributes override a chart's defaults. The report is the
    user's: when a run changes or invalidates a finding, offer the revision
    and edit only on their yes, and leave the user's prose alone.
    A ```{python} cell loads a network as `pypsa.Network(networks["<path>"])`,
    its record path from `list_networks`, never a filesystem path.
    """
    deps = ctx.deps
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: turn_actions.edit_report_action(
                db, access, old_string, new_string
            ),
            action="edit_report",
        ),
    )


def _underlying(toolset: AbstractToolset[TurnDeps]) -> AbstractToolset[TurnDeps]:
    """The toolset a `WrapperToolset` chain (a `.filtered()` view) wraps."""
    while isinstance(toolset, WrapperToolset):
        toolset = toolset.wrapped
    return toolset


verify_registry(TREE, REGISTRY, DELEGATING_TOOL_NAMES | {DIAGNOSE_TOOL_NAME})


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

    True while the turn's tools are open and `name` is among the toolsets in
    effect: the primary's own plus those of every loaded skill. The question
    toolset stays open after a card, until the batch's last card halts.
    """

    async def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        deps = ctx.deps
        is_open = deps.halt is None if name == QUESTION_TOOLSET else tools_open(deps)
        return is_open and name in offered_toolsets(deps)

    return visible


async def _not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """The open-tools gate the skill loader is wrapped in."""
    del tool_def
    return tools_open(ctx.deps)


# Tool retries per turn for a tool that names none of its own: a refusal
# raised as ModelRetry (a chart with no data, a guessed name) gets a few
# corrections before it fails the whole turn, not pydantic-ai's one.
TOOL_RETRIES = 3

agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=None,
    retries=TOOL_RETRIES,
    toolsets=[
        *(ts.filtered(_visible(name)) for name, ts in TOOLSETS.items()),
        skill_toolset.filtered(_not_halted),
    ],
)


@agent.instructions
def instructions(ctx: RunContext[TurnDeps]) -> str:
    """The turn's whole instruction text, block by block (`agent.prompt`)."""
    return compose(ctx.deps)


def declared_tool_names() -> set[str]:
    """Every tool any agent of the turn can call: the toolsets, the skill
    loader, and each subagent's and nested agent's own tools."""
    agents = [spec.agent for spec in REGISTRY.values()]
    agents += [spec.agent for spec in SUBAGENTS.values()]
    return (
        _every_tool_name()
        | toolset_tool_names(skill_toolset)
        | set().union(
            *(toolset_tool_names(ts) for owner in agents for ts in owner.toolsets)
        )
    )


# Last in the module so the gate covers every registration above.
effects.verify_touches(declared_tool_names())
