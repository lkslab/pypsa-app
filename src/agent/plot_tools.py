"""Plot registry tools: discovery and deterministic render, over the same
registry the report page's own plot component draws from. Both only reach
the app's back channel, so they need a project but no exec config.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import back_channel
from agent.deps import TurnDeps
from agent.project_dir import project_present as _project_present

plot_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def list_plots_impl(deps: TurnDeps) -> dict[str, Any]:
    """List every registered plot kind through the app's back channel."""
    return await back_channel(deps, "GET", "/plots/kinds")


async def render_plot_impl(
    deps: TurnDeps,
    kind: str,
    network: str,
    params: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Render one chart for a network through the app's back channel."""
    project_id = deps.project.project_id if deps.project is not None else None
    return await back_channel(
        deps,
        "POST",
        "/plots/render",
        json={
            "kind": kind,
            "project_id": project_id,
            "network": network,
            "params": params or {},
        },
    )


@plot_toolset.tool(prepare=_project_present)
async def list_plots(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List every registered plot kind: its title, params and chart types.

    Call this before render_plot to see which kinds exist and what params
    each one accepts.
    """
    return await list_plots_impl(ctx.deps)


@plot_toolset.tool(prepare=_project_present)
async def render_plot(
    ctx: RunContext[TurnDeps],
    kind: str,
    network: str,
    params: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Render one deterministic chart for a network, the same chart the
    report page draws from this same registry.

    network is the record path from list_networks.

    Call query_network first for any number you plan to quote in prose --
    this tool's own frame backs the chart, it is not a source to quote from
    directly. The chat already shows the rendered chart automatically. The
    response's `directive` field is a `::plot{...}` line only for pasting
    into a report, to show the identical chart there.
    """
    return await render_plot_impl(ctx.deps, kind, network, params)
