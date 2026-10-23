"""The main agent's plotting dispatch: put catalogue plots on a network's
Results board (lkslab/pypsa-app#495).

Shows whenever the turn has a project: the plots are read off the project's
records through the app, so neither an exec config nor the study's stage is
needed. Registered in `agent.tools.TOOLSETS` as `network`, which Bob's
config (`agents/bob.md`) lists.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.boards import ShowPlotItem
from pypsa_app.backend.services.agent.board_actions import show_plots_action

network_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatch unless the turn has a project to hold networks."""
    return tool_def if ctx.deps.project is not None else None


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
