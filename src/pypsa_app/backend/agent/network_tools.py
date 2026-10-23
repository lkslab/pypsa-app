"""The main agent's plotting dispatch: chart one project network, or a set.

Runs the nested network analyst (`agent.network_analyst`) and hands the
outer model the typed brief as a dict. Shows whenever the turn has a
project: the analyst reads the network through the app, so neither an exec
config nor the study's stage is needed. Registered in `agent.tools.TOOLSETS`
as `network`, which Bob's config (`agents/bob.md`) lists.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.network_analyst import run_network_analyst
from pypsa_app.backend.schemas.boards import ShowPlotItem
from pypsa_app.backend.services.agent.board_actions import show_plots_action

network_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


async def _project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatch unless the turn has a project to hold networks."""
    return tool_def if ctx.deps.project is not None else None


@effects.tool(network_toolset, touches=frozenset(), prepare=_project_present)
async def plot_network(
    ctx: RunContext[TurnDeps], network_paths: list[str], request: str | None = None
) -> dict[str, Any]:
    """Chart one or several of the project's networks with the app's standard figures.

    A nested analyst reads the networks by record path and has the app draw
    the basic set: the model's structure (what converts into what), capacity
    by carrier, and for a solved network the energy flows and the dispatch
    over time. The app's map lens in the network's tab shows capacity on a
    map, so the set leaves that out; a request naming a map gets it. With
    several paths the analyst compares them, capacity by carrier across the
    set and the annual cost across the set when all are solved, then draws
    the first network's own charts; the first path is the reference the
    deltas are against. Returns the figures, each with its id, caption,
    headline and gist ready for `edit_report`, headline_numbers, gaps and a
    plain_summary. The charts show in the chat as they are drawn; tell the
    user the numbers plainly with their units and file the significant
    ones in Findings in the same turn. Dispatch on the user's own ask for
    charts (an accepted offer counts) and on any ask for a network's
    numbers: its dispatch, its energy or cost by carrier, its total cost
    (capex plus opex; a stored network holds no objective), whether a
    result looks sensible; a question about what the project holds is
    answered from the network list.

    Args:
        network_paths: The networks' record paths, from the project's
            network list, the reference first.
        request: One chart or answer the user asked for instead of the basic
            set, in words (a cost split or the total cost, energy by
            carrier, prices over a week, a sanity check of the result, a
            comparison of one quantity); the analyst draws that one alone.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_network_analyst(
        ctx.deps,
        network_paths=network_paths,
        request=request,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()


@effects.tool(network_toolset, touches=frozenset({"boards"}), prepare=_project_present)
async def show_plots(
    ctx: RunContext[TurnDeps], items: list[ShowPlotItem]
) -> dict[str, Any]:
    """Put catalogue plots on a network's Results board, where the user sees them.

    Each item names a plot by its ledger row id, `<network path>#<plot slug>`,
    from the Plots lines of the project's network list; the slugs and what
    each plot answers are in the legend there. The chart renders in the
    Results section of the network's tab and the chat gets a card for it, so
    say one sentence about what to look for and never describe the figure.
    Several items are several cards, in the order given. Use it when the
    user asks for a chart or accepts an offer of one; a number is answered
    in words.

    To adjust a chart already on the board, send the same row id with
    `query` holding only the parameters to change (the plot's own query
    fields, nothing else is adjustable) and `replace_entry_id` set to the
    entry's id, so the adjusted chart takes its place. An unknown row id or
    a plot the network cannot draw returns {"error": ...} naming the reason.
    """
    return await show_plots_impl(ctx.deps, items)


async def show_plots_impl(deps: TurnDeps, items: list[ShowPlotItem]) -> dict[str, Any]:
    """`show_plots` over the deps alone, the tool's body and what tests call."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: show_plots_action(
                db, access, items, message_id=deps.message_id
            ),
            action="show_plots",
        ),
    )
