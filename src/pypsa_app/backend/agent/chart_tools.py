"""Chart tools: source discovery and chart creation over the app's back
channel. A chart is a definition the app renders live, so neither tool needs
an exec config, only a project.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent.back_channel import (
    BackChannelError,
    back_channel,
    error_result,
    send,
)
from pypsa_app.backend.agent.deps import TurnDeps, json_list
from pypsa_app.backend.agent.project_dir import project_present as _project_present

chart_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def list_chart_sources_impl(deps: TurnDeps) -> dict[str, Any]:
    """Every chart source with its forms and query schema, under `sources`."""
    try:
        response = await send(deps, "GET", "/charts/sources")
    except BackChannelError as e:
        return await error_result(deps, e)
    return {"sources": json_list(response)}


async def create_chart_impl(
    deps: TurnDeps,
    source: str,
    networks: list[str],
    query: dict[str, Any] | None = None,
    form: str | None = None,
    facet: str | None = None,
) -> dict[str, Any]:
    """Validate and render one chart definition; return what the model places."""
    assert deps.project is not None  # noqa: S101 prepare=_project_present
    result = await back_channel(
        deps,
        "POST",
        "/charts/render",
        json={
            "project_id": deps.project.project_id,
            "source": source,
            "form": form,
            "query": query or {},
            "networks": networks,
            "facet": facet,
        },
    )
    if "error" in result:
        return result
    return {
        "definition": result["definition"],
        "directive": result["directive"],
        "title": result["title"],
        "lint": result["lint"],
        "project_id": deps.project.project_id,
    }


@chart_toolset.tool(prepare=_project_present)
async def list_chart_sources(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List every chart source: its description, the forms it draws (each with
    how many networks it takes and whether it needs a time axis) and the JSON
    schema of its query.

    Call this before create_chart, and read a source's query_schema before
    filling query.
    """
    return await list_chart_sources_impl(ctx.deps)


@chart_toolset.tool(prepare=_project_present)
async def create_chart(
    ctx: RunContext[TurnDeps],
    source: str,
    networks: list[str],
    query: dict[str, Any] | None = None,
    form: str | None = None,
    facet: str | None = None,
) -> dict[str, Any]:
    """Validate and render a chart: a source, optionally a form, its query and
    the networks it draws.

    `networks` are record paths from list_networks, in the order the chart
    draws them. `form` defaults to the source's own; list_chart_sources says
    which forms a source draws. A refusal names the field or rule to change;
    fix the arguments and call again. Nothing is stored: the result's
    `directive` is the whole chart (source, form, networks, query), a
    `::chart{...}` line to paste as is into a finding or a message. To change
    the chart's content (source, form, query, networks), call again; the
    directive's own attributes are for the frame (title, subtitle, caption, credit,
    width)
    and a network path repair. `facet` splits a statistics chart into small
    multiples, one panel per value of `network` or a groupby column (at most
    9 panels), with x and series chosen per panel as usual. The
    result also carries `title` and `lint`: the encoding the chart resolved to
    (x, series, series_count, points, unit) plus notes about anything
    collapsed. Read it to check the chart says what you intend before you
    quote it.
    """
    return await create_chart_impl(ctx.deps, source, networks, query, form, facet)
