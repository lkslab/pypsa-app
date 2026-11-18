"""The charts family: chart creation from a typed definition, no exec needed.

`catalog` renders the family text's chart catalog from the definition variants;
the presets come from `services/charts/presets.py`.
"""

from typing import Any

from annotated_types import MaxLen
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import ChartPart, ChartRefPart
from pypsa_app.backend.schemas.boards import PlaceItem
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_NETWORKS,
    ChartDefinition,
    ChartVariant,
)
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.presets import presets_prose
from pypsa_app.backend.services.charts.render import render_chart_response
from recordstats import METRICS

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="charts", max_retries=3)


def available(deps: TurnDeps) -> bool:
    """The chart tools show on every turn."""
    del deps
    return True


def catalog() -> str:
    """The chart catalog: one block per variant, then the limits every chart keeps.

    A block is `source: DESCRIPTION` with the networks bound, then one
    `- form: description` line per form flagged `needs time` and `facets`.
    The limits name `MAX_SERIES`, `MAX_PANELS`, `MAX_NETWORKS` and the metrics
    `METRICS` marks non-additive.
    """
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )
    limits = (
        f"Limits: at most {MAX_SERIES} series, at most {MAX_PANELS} panels and "
        f"at most {MAX_NETWORKS} networks on one chart; cannot be summed across "
        f"components: {intensive}."
    )
    return "\n\n".join([*(_variant_block(v) for v in CHART_VARIANTS), limits])


def _variant_block(variant: ChartVariant) -> str:
    (bound,) = (
        rule.max_length
        for rule in variant.model_fields["networks"].metadata
        if isinstance(rule, MaxLen)
    )
    networks = "draws one network" if bound == 1 else f"draws up to {bound} networks"
    lines = [f"{source_of(variant)}: {variant.DESCRIPTION} ({networks})"]
    for form, rule in variant.FORMS.items():
        flags = [
            flag
            for flag, on in (
                ("needs time", rule.needs_time),
                ("facets", rule.facets),
                ("marks", rule.marks),
            )
            if on
        ]
        flagged = f" [{', '.join(flags)}]" if flags else ""
        lines.append(f"- {form}: {rule.description}{flagged}")
    return "\n".join(lines)


instructions = family.instructions(
    toolset, available, catalog=catalog(), presets=presets_prose()
)


@effects.tool(toolset, touches=frozenset(), part=ChartPart)
async def create_chart(
    ctx: RunContext[TurnDeps], definition: ChartDefinition
) -> dict[str, Any]:
    """Validate and render a chart from its definition: a source, its form, its
    query and the networks it draws.

    `networks` are record paths from list_networks, in the order the chart
    draws them. `form` defaults to the source's own. A refusal names the field
    or rule to change; fix the definition and call again. Nothing is stored:
    the result's `directive` is the whole chart (source, form, networks,
    query), a `::chart{...}` line to paste as is into a finding or a message.
    To change the chart's content (source, form, query, networks), call again;
    the directive's own attributes are for the frame (title, subtitle,
    caption, credit, width) and a network path repair. `facet` splits a
    statistics chart into small multiples, one panel per value of `network` or
    a groupby column (the catalog states the panel cap), with x and series chosen
    per panel as usual. `fold` keeps the top n series by absolute total and sums
    the rest into one `Other` (additive metrics only), for balances with more
    series than the cap; the lint notes how many were folded. `marks` on a
    duration_curve draws a mean line and threshold shares, e.g.
    `{"mean": true, "above": [100]}`. The result also carries `title` and
    `lint`: the encoding the chart resolved to (x, series, series_count,
    points, unit) plus notes about anything collapsed. Read it to
    check the chart says what you intend before you quote it.
    """
    try:
        rendered = await calls.call(
            ctx.deps,
            lambda _db, access: render_chart_response(access.project, definition),
            action="create_chart",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    shown = rendered.model_dump(
        mode="json", include={"definition", "directive", "title", "lint"}
    )
    return {**shown, "project_id": ctx.deps.project.project_id}


@effects.tool(toolset, touches=frozenset({"boards"}), part=ChartRefPart)
async def place_charts(
    ctx: RunContext[TurnDeps], network: str, items: list[PlaceItem]
) -> dict[str, Any]:
    """Put figures on a network's board, where the user finds them again.

    `network` is the record path from list_networks. Each item is a
    `definition` (as for create_chart, over that network), an optional
    `caption`, and an optional `replace`: the entry id of a figure on the
    board to swap this one in for (a catalogue slug or a uuid from
    describe_network). Placing a definition already on the board is a no-op
    that returns the existing entry with `existing` true. The batch is all or
    none: a refusal names the item to fix and nothing is placed. Each placed
    entry shows in chat as a card opening it on the board.
    """
    try:
        placed = await calls.call(
            ctx.deps,
            lambda db, access: boards.place_charts(
                db, access, "network", network, items, ctx.deps.message_id
            ),
            action="place_charts",
            write=True,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    project_id = ctx.deps.project.project_id
    return {
        "placed": [
            {
                "project_id": project_id,
                "scope_kind": "network",
                "scope_id": network,
                **p.model_dump(mode="json"),
            }
            for p in placed
        ]
    }
