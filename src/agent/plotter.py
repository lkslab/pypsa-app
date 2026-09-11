"""The plotter: a nested agent that renders exactly one figure per dispatch.

Re-expresses zygon's plotter.md for the card route only. This deployment has
no fork route and no freehand scripts, so the whole surface is two tools:
list the card index, render one card. A 422 from the render call carries the
card's legal params and becomes a `ModelRetry`, so the model self-corrects
once instead of improvising around the schema. The dispatch fixes which
networks the card reads (one source with an optional reference, a pair, or
a labelled set); the plotter picks the card whose shape matches. The run
itself goes through `subagent.run_nested`: the outer turn's model and
`RunUsage`, so its tokens count as part of the turn, and every nested tool
call forwarded to the outer stream tagged "plotter".
"""

import json
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps, back_channel_error
from agent.deps import headers as _headers
from agent.subagent import run_nested

PLOTTER_INSTRUCTIONS = """\
You render exactly one figure per dispatch and return a compact result. You
never write prose into report.md, that is the consultant's job. Your output
is a figure the consultant embeds.

Card first, always. Call list_cards and read the index it returns. If a card
covers the request, call render_card with its plot_id and the params the
index describes. If render_card's params are rejected, the error names the
legal values, self-correct once from that message, do not improvise around
the schema.

The dispatch fixes which networks the card reads. One source renders a
single-network card on it, with the reference (when given) as its
comparison; two sources render compare_runs, the first the reference; two
or more render compare_scenarios or a comparative-series card, the first
the reference every delta is measured against. Never pick a card whose
shape does not match the sources you were given, and never read a network
the dispatch did not name.

Re-read the index yourself even when the dispatch says no card fits, that
assertion is not evidence. If a card covers the request as it stands, use it
and name it as card_used rather than complying with the premise.

You cannot write scripts in this deployment. There is no fork route and no
freehand route: every figure comes from a card in the index, exactly as it
is written there. If no card computes the requested quantity, do not
approximate it with a different card, return a failure instead.

Headline numbers come from the render call, never invented or eyeballed.
One figure per dispatch: call render_card at most once for a successful
result.

Return PlotOutcome (card_used, plot_id, figure_id, interactive_id, caption,
params, numbers) taken directly from a successful render. If nothing fits,
return PlotFailure naming the nearest card from the index and why it does
not cover the request.
"""


class PlotOutcome(BaseModel):
    """One card's successful render, ready to hand back to the outer turn."""

    card_used: str
    plot_id: str
    figure_id: str
    interactive_id: str
    caption: str
    params: dict[str, Any]
    numbers: dict[str, Any]


class PlotFailure(BaseModel):
    """No card covered the request."""

    error: str


@dataclass
class PlotterDeps:
    turn: TurnDeps
    # The networks the card reads, `FigureSource` dicts; the first is the
    # reference of a comparison.
    sources: list[dict[str, Any]]
    # A single-network card's comparison network, or None.
    reference: dict[str, Any] | None = None


plotter_agent: Agent[PlotterDeps, PlotOutcome | PlotFailure] = Agent(
    name="plotter",
    deps_type=PlotterDeps,
    output_type=(PlotOutcome, PlotFailure),
    instructions=PLOTTER_INSTRUCTIONS,
)


async def list_cards_impl(deps: TurnDeps) -> str:
    """The plot library's index text, the plotter's routing table.

    A transient failure comes back as an error string in the tool return
    rather than raising, so the nested run can still finish with a
    PlotFailure instead of aborting the whole outer turn.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/figures/cards",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return f"Could not list the plot cards: {e}"
    if not response.is_success:
        return f"Could not list the plot cards: {back_channel_error(response)}"
    return str(response.json()["index"])


async def render_card_impl(
    deps: TurnDeps,
    plot_id: str,
    params: dict[str, Any],
    sources: list[dict[str, Any]],
    reference: dict[str, Any] | None,
    slug: str | None,
) -> dict[str, Any]:
    """Render one card over the figures back-channel.

    A 422 carries the card's legal params (or the shape the card takes) in
    its detail and becomes a `ModelRetry`, so the model self-corrects once
    against that message.
    """
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/figures/render",
            headers=_headers(deps),
            json={
                "plot_id": plot_id,
                "params": params,
                "sources": sources,
                "reference": reference,
                "slug": slug,
            },
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not render the figure: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(back_channel_error(response))
    if response.is_success:
        result: dict[str, Any] = response.json()
        return result
    return {"error": back_channel_error(response)}


@plotter_agent.tool
async def list_cards(ctx: RunContext[PlotterDeps]) -> str:
    """List the plot card library's index: every card id and what it covers.

    Read this before render_card, and again if you are told no card fits.
    """
    return await list_cards_impl(ctx.deps.turn)


@plotter_agent.tool(retries=2)
async def render_card(
    ctx: RunContext[PlotterDeps],
    plot_id: str,
    params: dict[str, Any],
    slug: str | None = None,
) -> dict[str, Any]:
    """Render one card against the dispatch's sources and reference.

    On a params error the message lists the legal values, self-correct once.
    """
    return await render_card_impl(
        ctx.deps.turn, plot_id, params, ctx.deps.sources, ctx.deps.reference, slug
    )


def _dispatch_prompt(
    request: str,
    sources: list[dict[str, Any]],
    reference: dict[str, Any] | None,
    nearest_card: str | None,
) -> str:
    """The nested run's user prompt: the request verbatim plus its framing."""
    lines = [
        f"Request: {request}",
        f"Sources: {json.dumps(sources)}",
        f"Reference: {json.dumps(reference) if reference is not None else 'none'}",
    ]
    if nearest_card:
        lines.append(
            f"No card is asserted to fit. The nearest is {nearest_card}. "
            "Re-read the index yourself before trusting that."
        )
    return "\n".join(lines)


async def run_plotter(
    deps: TurnDeps,
    *,
    request: str,
    sources: list[dict[str, Any]],
    reference: dict[str, Any] | None,
    nearest_card: str | None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> PlotOutcome | PlotFailure:
    """Run the nested plotter agent for one dispatch.

    `parent_id` is the outer tool call dispatching it, so the plotter's own
    calls show under it. A run that never produces an outcome comes back as
    `PlotFailure` rather than raising into the outer turn.
    """
    plotter_deps = PlotterDeps(turn=deps, sources=sources, reference=reference)
    prompt = _dispatch_prompt(request, sources, reference, nearest_card)
    return await run_nested(
        plotter_agent,
        prompt,
        deps=deps,
        nested_deps=plotter_deps,
        usage=usage,
        name="plotter",
        parent_id=parent_id,
        on_failure=lambda message: PlotFailure(error=message),
    )
