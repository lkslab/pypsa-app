"""The main agent's plotting dispatch: chart one project network.

Runs the nested network analyst (`agent.network_analyst`) and hands the
outer model the typed brief as a dict. Shows whenever the turn has a
project: the analyst reads the network through the app, so neither an exec
config nor the study's stage is needed. Imports neither `agent.tools` nor
`agent.bob`; both register this toolset.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.network_analyst import run_network_analyst

network_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


async def _project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatch unless the turn has a project to hold networks."""
    return tool_def if ctx.deps.project is not None else None


@network_toolset.tool(prepare=_project_present)
async def plot_network(
    ctx: RunContext[TurnDeps], network_id: str, request: str | None = None
) -> dict[str, Any]:
    """Chart one of the project's networks with the app's standard figures.

    A nested analyst reads the network by id and has the app draw the basic
    set: the model's structure (what converts into what), capacity by
    carrier, the capacity map, and for a solved network the energy flows and
    the dispatch over time. Returns the figures with their ids and captions,
    headline_numbers, draft_bullets, gaps and a plain_summary. The charts
    show in the chat as they are drawn; tell the user the numbers plainly
    with their units.

    Args:
        network_id: The network's id, from the project's network list.
        request: One chart the user asked for instead of the basic set, in
            words (a cost split, prices over a week); the analyst draws that
            one alone.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_network_analyst(
        ctx.deps,
        network_id=network_id,
        request=request,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
