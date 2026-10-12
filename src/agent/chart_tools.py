"""Chart tools: recipe discovery and chart creation over the app's back
channel. A chart is a stored recipe call the app renders live, so neither
tool needs an exec config, only a project.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, back_channel, error_result, send
from agent.deps import TurnDeps, json_list
from agent.project_dir import project_present as _project_present

chart_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def list_recipes_impl(deps: TurnDeps) -> dict[str, Any]:
    """Every registered chart recipe, under one `recipes` key."""
    try:
        response = await send(deps, "GET", "/agent/charts/recipes")
    except BackChannelError as e:
        return await error_result(deps, e)
    return {"recipes": json_list(response)}


async def create_chart_impl(
    deps: TurnDeps,
    recipe: str,
    networks: list[str],
    params: dict[str, Any],
) -> dict[str, Any]:
    """Store one chart and return what the model needs to place it."""
    result = await back_channel(
        deps,
        "POST",
        "/agent/charts",
        json={"recipe": recipe, "networks": networks, "params": params},
    )
    if "chart_id" in result and deps.project is not None:
        # The chat part links the chart to its project; the route's response
        # leaves that to the turn, which already knows it.
        result["project_id"] = deps.project.project_id
    return result


@chart_toolset.tool(prepare=_project_present)
async def list_recipes(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List every chart recipe: its name, description, how many networks it
    takes (max_networks) and the JSON schema of its params.

    Call this before create_chart, and read a recipe's params_schema before
    filling params.
    """
    return await list_recipes_impl(ctx.deps)


@chart_toolset.tool(prepare=_project_present)
async def create_chart(
    ctx: RunContext[TurnDeps],
    recipe: str,
    networks: list[str],
    params: dict[str, Any],
) -> dict[str, Any]:
    """Store a chart from a recipe over one or more networks.

    `networks` are record paths from list_networks, in the order the chart
    draws them. A refusal names the field or rule to change; fix params and
    call again. The result carries `directive` (the `::chart{id="..."}` line
    to paste into a finding or a message), `title`, and `lint` when present:
    the encoding the chart resolved to (x, series, series_count, points,
    unit) plus notes about anything collapsed. Read it to check the chart
    says what you intend before you quote it.
    """
    return await create_chart_impl(ctx.deps, recipe, networks, params)
