"""The charts family: chart source discovery and chart creation, no exec needed."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.charts import ChartRenderRequest
from pypsa_app.backend.services.charts.presets import presets_prose
from pypsa_app.backend.services.charts.registry import source_infos
from pypsa_app.backend.services.charts.render import render_chart_response

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="charts")


def available(deps: TurnDeps) -> bool:
    """The chart tools show on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available, presets=presets_prose())


@effects.tool(toolset, touches=frozenset())
async def list_chart_sources(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List every chart source: its description, the forms it draws (each with
    how many networks it takes and whether it needs a time axis) and the JSON
    schema of its query.

    Call this before create_chart, and read a source's query_schema before
    filling query.
    """
    try:
        sources = await calls.call(
            ctx.deps,
            lambda _db, _access: source_infos(),
            action="list_chart_sources",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return {"sources": [source.model_dump(mode="json") for source in sources]}


@effects.tool(toolset, touches=frozenset(), part=ChartPart)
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
    try:
        rendered = await calls.call(
            ctx.deps,
            lambda _db, access: render_chart_response(
                access.project,
                ChartRenderRequest(
                    project_id=ctx.deps.project_id,
                    source=source,
                    form=form,
                    query=query or {},
                    networks=networks,
                    facet=facet,
                ),
            ),
            action="create_chart",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    shown = rendered.model_dump(
        mode="json", include={"definition", "directive", "title", "lint"}
    )
    return {**shown, "project_id": ctx.deps.project.project_id}
