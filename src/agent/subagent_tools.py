"""Grant-derived toolsets and the cached Agent builder for subagents.

A subagent's tools come from nowhere but its `grants`: each grant maps to a
fixed slice of the consultant's own tool wrappers (scoped to the grant's
prefixes for the two workdir grants), copied here with the same model-facing
name and docstring so the model recognises them across a dispatch. No
exec-config prepare filters run here, unlike the consultant's tools: the
impls' own `_require_project_dir` still refuses safely when exec or project
is missing, so a subagent granted a workdir tool without exec configured
just gets a clean refusal instead of an unsandboxed call.

`build_agent` turns one config into one pydantic-ai `Agent`, cached by the
config object so a config registered twice with identical fields intentionally
shares an Agent, and a config that differs in any field (a rebuilt one, as
tests do) gets its own.
"""

import functools
import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

from agent.artifact_tools import (
    edit_artifact_impl,
    read_artifact_impl,
    write_artifact_impl,
)
from agent.knowledge import Model, RecipeBook
from agent.knowledge_tools import (
    DEFAULT_MODEL,
    get_data_quality_impl,
    get_method_impl,
    get_recipe_impl,
    get_topic_card_impl,
    list_topics_impl,
)
from agent.subagents import (
    ArtifactsGrant,
    DispatchGrant,
    FiguresGrant,
    Grant,
    KnowledgeGrant,
    ShellGrant,
    SubagentConfig,
    SubagentDeps,
    WorkdirReadGrant,
    WorkdirWriteGrant,
    dispatcher_tool,
    registered,
)
from agent.tools import (
    attach_figure_impl,
    edit_file_impl,
    monitor_instructions,
    read_file_impl,
    run_python_impl,
    run_shell_impl,
    write_file_impl,
)

if TYPE_CHECKING:
    from agent.deps import TurnDeps

Deps = SubagentDeps[Any]


async def _halt_gate(ctx: RunContext[Deps], tool_def: ToolDefinition) -> bool:
    """Hide every tool once the underlying turn halts, for the rest of it."""
    del tool_def
    return ctx.deps.turn.halt is None


async def _knowledge_gate(ctx: RunContext[Deps], tool_def: ToolDefinition) -> bool:
    """Hide the retrieval tools unless the turn carries a knowledge config.

    Mirrors `knowledge_tools._knowledge_enabled`.
    """
    del tool_def
    return ctx.deps.turn.knowledge is not None


# --- grant -> toolset --------------------------------------------------------


def _knowledge_toolset() -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool
    async def list_topics(
        ctx: RunContext[Deps], model: Model = DEFAULT_MODEL
    ) -> list[dict[str, Any]]:
        """List the knowledge-base topics for a model, best-covered first.

        Each row carries the topic's coverage, so you can see before opening a card
        whether the topic is actually wired up. Start here when scoping a study.

        Args:
            model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        """
        return await list_topics_impl(ctx.deps.turn, model)

    @toolset.tool
    async def get_topic_card(
        ctx: RunContext[Deps], topic_id: str, model: Model = DEFAULT_MODEL
    ) -> dict[str, Any]:
        """Open one topic card, its coverage and gaps, then its recipes and methods.

        Read `coverage` and `gap_assessment` before anything else and tell the user
        what is not covered. A card with `usable: false` cannot scope a study.

        Args:
            model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
            topic_id: The topic's id from `list_topics`.
        """
        return await get_topic_card_impl(ctx.deps.turn, model, topic_id)

    @toolset.tool
    async def get_recipe(
        ctx: RunContext[Deps],
        book: RecipeBook,
        recipe_id: str,
        model: Model = DEFAULT_MODEL,
    ) -> dict[str, Any]:
        """Fetch one recipe from a book, as it applies to this model.

        `section` holds the components, carriers and config keys for the requested
        model only. Never apply a recipe to a model it has no section for.

        Args:
            model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
            book: The recipe book the topic card names.
            recipe_id: The recipe's id from the topic card.
        """
        return await get_recipe_impl(ctx.deps.turn, model, book, recipe_id)

    @toolset.tool
    async def get_method(
        ctx: RunContext[Deps], method_id: str, model: Model = DEFAULT_MODEL
    ) -> dict[str, Any]:
        """Fetch one analysis method's spec, as it applies to this model.

        `section` holds the statistic and grouping to compute. A method whose
        status is not `verified` carries a note, repeat that caveat to the user.

        Args:
            model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
            method_id: The method's id from the topic card.
        """
        return await get_method_impl(ctx.deps.turn, model, method_id)

    @toolset.tool
    async def get_data_quality(
        ctx: RunContext[Deps], country: str, model: Model = DEFAULT_MODEL
    ) -> dict[str, Any]:
        """Fetch a country's data-quality scorecard by two-letter ISO code (e.g. DE).

        Use it before making claims about a country's results, and pass on the
        weak spots it lists.

        Args:
            model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
            country: Two-letter ISO code.
        """
        return await get_data_quality_impl(ctx.deps.turn, model, country)

    return toolset


def _workdir_read_toolset(grant: WorkdirReadGrant) -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool
    async def read_file(ctx: RunContext[Deps], path: str) -> str:
        """Read a file from the project dir. The path is relative to its root."""
        return await read_file_impl(ctx.deps.turn, path, scope=grant.prefixes)

    return toolset


def _workdir_write_toolset(grant: WorkdirWriteGrant) -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool
    async def write_file(
        ctx: RunContext[Deps], path: str, content: str
    ) -> dict[str, Any]:
        """Write a file in the project dir. The path is relative to its root."""
        return await write_file_impl(ctx.deps.turn, path, content, scope=grant.prefixes)

    @toolset.tool
    async def edit_file(
        ctx: RunContext[Deps], path: str, old_string: str, new_string: str
    ) -> dict[str, Any]:
        """Replace one exact, unique occurrence of old_string in a project-dir file."""
        return await edit_file_impl(
            ctx.deps.turn, path, old_string, new_string, scope=grant.prefixes
        )

    return toolset


def _shell_toolset() -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool
    async def run_shell(ctx: RunContext[Deps], command: str) -> dict[str, Any]:
        """Run a shell command in the project dir. Returns stdout, stderr and exit code."""  # noqa: E501 docstring mirrors the consultant twin verbatim
        return await run_shell_impl(ctx.deps.turn, command)

    @toolset.tool
    async def run_python(ctx: RunContext[Deps], script: str) -> dict[str, Any]:
        """Run a Python script in the project dir. Returns stdout, stderr and exit code."""  # noqa: E501 docstring mirrors the consultant twin verbatim
        return await run_python_impl(ctx.deps.turn, script)

    return toolset


def _artifacts_toolset() -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool
    async def read_artifact(ctx: RunContext[Deps], name: str) -> str:
        """Read a tracked artifact: report.md, tracker.yaml or bundle.yaml.

        report.md and tracker.yaml scaffold themselves on first read. bundle.yaml
        does not exist until the first write_artifact call.
        """
        return await read_artifact_impl(ctx.deps.turn, name)

    @toolset.tool
    async def write_artifact(
        ctx: RunContext[Deps], name: str, content: str
    ) -> dict[str, Any]:
        """Write one of the session's tracked artifacts and run its referee check.

        Returns a verdict of pass/warn/fail/skip findings. Any finding at level
        fail ([FAIL]) must be fixed before moving on. The write persists even
        when the verdict fails, so fix it with a follow-up edit_artifact call.
        """
        return await write_artifact_impl(ctx.deps.turn, name, content)

    @toolset.tool
    async def edit_artifact(
        ctx: RunContext[Deps], name: str, old_string: str, new_string: str
    ) -> dict[str, Any]:
        """Replace the single occurrence of old_string in a tracked artifact.

        Runs the same referee check as write_artifact. Any finding at level fail
        ([FAIL]) in the returned verdict must be fixed before moving on.
        """
        return await edit_artifact_impl(ctx.deps.turn, name, old_string, new_string)

    return toolset


def _figures_toolset() -> FunctionToolset[Deps]:
    toolset: FunctionToolset[Deps] = FunctionToolset()

    @toolset.tool(retries=2)
    async def attach_figure(
        ctx: RunContext[Deps],
        path: str,
        name: str,
        caption: str = "",
        figure_id: str | None = None,
    ) -> dict[str, Any]:
        """Attach a figure file from the project dir to the chat.

        A `.json` file is a chart following the figure.json contract (see the
        figure guide in your instructions); `.png`, `.svg` and `.html` files are
        shown as static files. The path is relative to the project directory.
        Pass `figure_id` from a prior attach to update that chart in place
        instead of creating a new one, the edit path for a revised chart. A
        rejected chart lists every finding with its JSON path and the fix;
        correct them and retry. Returns the created figure's reference, which is
        shown inline in the conversation.
        """
        return await attach_figure_impl(ctx.deps.turn, path, name, caption, figure_id)

    return toolset


def _dispatch_toolset() -> FunctionToolset[Deps]:
    """One dispatcher tool per currently registered subagent config.

    Built fresh each time a grant is resolved into a toolset (at `build_agent`
    time), from a subagent's own run, mapping its `SubagentDeps` back onto the
    `TurnDeps` the back channel needs.
    """
    tools = [dispatcher_tool(other, lambda deps: deps.turn) for other in registered()]
    return FunctionToolset(tools=tools)


def _grant_toolset(grant: Grant) -> AbstractToolset[Deps]:  # noqa: PLR0911 one branch per grant type, exhaustive
    """The unfiltered toolset one grant exposes."""
    if isinstance(grant, KnowledgeGrant):
        return _knowledge_toolset().filtered(_knowledge_gate)
    if isinstance(grant, WorkdirReadGrant):
        return _workdir_read_toolset(grant)
    if isinstance(grant, WorkdirWriteGrant):
        return _workdir_write_toolset(grant)
    if isinstance(grant, ShellGrant):
        return _shell_toolset()
    if isinstance(grant, ArtifactsGrant):
        return _artifacts_toolset()
    if isinstance(grant, FiguresGrant):
        return _figures_toolset()
    if isinstance(grant, DispatchGrant):
        return _dispatch_toolset()
    msg = f"unknown grant type: {grant!r}"  # pragma: no cover, Grant is exhaustive
    raise TypeError(msg)


def toolsets_for(config: SubagentConfig[Any]) -> list[AbstractToolset[Deps]]:
    """Every toolset `config.grants` exposes, each gated on the turn not halting."""
    return [_grant_toolset(grant).filtered(_halt_gate) for grant in config.grants]


# --- instructions -------------------------------------------------------------


def _wrap_dynamic_instructions(
    fn: Callable[[RunContext[Deps]], str | Awaitable[str]],
) -> Callable[[RunContext[Deps]], Awaitable[str]]:
    """Normalize a config's sync-or-async instructions callable to always-async."""

    async def wrapped(ctx: RunContext[Deps]) -> str:
        result = fn(ctx)
        if inspect.isawaitable(result):
            return await result
        return result

    return wrapped


def _monitor_instructions(ctx: RunContext[Deps]) -> str:
    """The subagent-side twin of `tools.monitor_instructions`, over `deps.turn`.

    Reuses the consultant's own implementation via a synthetic `RunContext`
    carrying the same model and usage but the underlying `TurnDeps`, so the
    armed-monitor and halt-notice wording never drifts between the two.
    """
    turn_ctx: RunContext[TurnDeps] = RunContext(
        deps=ctx.deps.turn, model=ctx.model, usage=ctx.usage
    )
    return monitor_instructions(turn_ctx) or ""


# --- agent builder -------------------------------------------------------------


@functools.cache
def build_agent(config: SubagentConfig[Any]) -> Agent[Deps, Any]:
    """Build (and cache) the pydantic-ai `Agent` running one subagent config.

    Cached by the config object itself: two configs equal in every field share
    an Agent, and a config that differs in any field (as a rebuilt one in
    tests does) gets its own, so `unregister` needs no cache-invalidation hook.
    """
    static_instructions = (
        config.instructions if isinstance(config.instructions, str) else None
    )
    built: Agent[Deps, Any] = Agent(
        name=config.name,
        deps_type=SubagentDeps,
        output_type=config.output_model or str,
        instructions=static_instructions,
        toolsets=toolsets_for(config),
    )
    if not isinstance(config.instructions, str):
        built.instructions(_wrap_dynamic_instructions(config.instructions))
    built.instructions(_monitor_instructions)
    return built
