"""The results analyst: a nested agent that renders a settled run's figures.

The consultant never chooses result figures itself. It hands the settled
run's id to the analyst, which reads where the run's network landed, renders
the results series through the plotter (each figure's source citing the
run, which the report contract requires), and returns the figures with
their report anchors, the headline numbers the renders produced, and draft
Results bullets. The consultant writes the report from that brief.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
plot call forwarded to the outer stream tagged "results_analyst", and the
plotter's own calls under each of those. Each rendered figure also goes out
as a live `figure` chip.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.plot_tools import plot_impl
from agent.subagent import run_nested
from agent.workdir import get_run_status_impl

RESULTS_INSTRUCTIONS = """\
You render the results series for one settled run and return a typed brief.
You never talk to the user and never write the report; the consultant
embeds your figures and writes the bullets from your numbers.

Call get_run_status first: it names the network the run produced. Then
render, with plot, in this order, one figure per call, each of which the
report contract expects at its anchor:
1. fig-result: the result figure, compare_runs (reference vs run per
   carrier, capacity or energy) when the question is a delta, otherwise the
   card that answers the question.
2. fig-energy-flows: energy_flows, the whole-system Sankey.
3. fig-capacity-map: network_map with layer fleet and optimised true, the
   optimised fleet on the map.
4. fig-dispatch-weeks: dispatch_weeks, how the run meets demand hour by
   hour.
Every figure is rendered on the run's network, which plot fixes for you.
Name the card and its params in the request, and pass the nearest card
when the plotter should know it. A figure that fails once is reported in
gaps, not retried into another card.

Headline numbers come from the renders' numbers, never invented or read
off a picture. draft_bullets are three to six plain-language bullets, each
one number or comparison, under twenty words, for the Results section.
plain_summary is two to four sentences for a lay reader.
"""

# Status, four renders with a retry each, the brief.
RESULTS_REQUEST_LIMIT = 12

Anchor = Literal[
    "fig-result", "fig-energy-flows", "fig-capacity-map", "fig-dispatch-weeks"
]


class ResultFigure(BaseModel):
    """One rendered results figure and the anchor it belongs at."""

    anchor: Anchor
    plot_id: str
    figure_id: str
    interactive_id: str = ""
    caption: str
    numbers: dict[str, Any] = Field(default_factory=dict)


class ResultsBrief(BaseModel):
    """A settled run's figures and numbers, for the consultant's Results."""

    run_id: str
    figures: list[ResultFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    draft_bullets: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class ResultsFailure(BaseModel):
    """The run's network could not be found or nothing rendered."""

    error: str


@dataclass
class ResultsDeps:
    turn: TurnDeps
    run_id: str
    question_is_delta: bool
    # Filled by get_run_status, read by plot.
    network_path: str | None = None
    model: str = "pypsa-eur"
    variant: str = "config.yaml"


results_agent: Agent[ResultsDeps, ResultsBrief | ResultsFailure] = Agent(
    deps_type=ResultsDeps,
    output_type=(ResultsBrief, ResultsFailure),
    instructions=RESULTS_INSTRUCTIONS,
)


@results_agent.tool
async def get_run_status(ctx: RunContext[ResultsDeps]) -> dict[str, Any]:
    """The run's status and the network it produced. Call it first."""
    status = await get_run_status_impl(ctx.deps.turn, ctx.deps.run_id)
    if status.get("network_path"):
        ctx.deps.network_path = str(status["network_path"])
        ctx.deps.model = str(status.get("model") or ctx.deps.model)
        ctx.deps.variant = str(status.get("variant") or ctx.deps.variant)
    return status


@results_agent.tool
async def plot(
    ctx: RunContext[ResultsDeps], request: str, nearest_card: str | None = None
) -> dict[str, Any]:
    """Render one figure on the run's network, the baseline as reference.

    Returns the figure's id, caption, params and numbers, or {"error": ...}.
    """
    deps = ctx.deps
    if deps.network_path is None:
        return {"error": "Call get_run_status first: the run's network is not known."}
    result = await plot_impl(
        deps.turn,
        request=request,
        source="network",
        network_path=deps.network_path,
        model=deps.model,
        variant=deps.variant,
        reference="auto",
        nearest_card=nearest_card,
        usage=ctx.usage,
        run_id=deps.run_id,
        parent_id=ctx.tool_call_id,
    )
    # The outer loop fires figure chips only for the outer agent's own plot
    # calls; a nested render announces its own so the figure shows live.
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("figure", result))
    return result


async def run_results_analyst(
    deps: TurnDeps,
    *,
    run_id: str,
    question_is_delta: bool,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ResultsBrief | ResultsFailure:
    """Render one settled run's results series, returning the brief or why not."""
    prompt = "\n".join(
        [
            f"Settled run: {run_id}",
            f"The question is a delta: {'yes' if question_is_delta else 'no'}",
        ]
    )
    return await run_nested(
        results_agent,
        prompt,
        deps=deps,
        nested_deps=ResultsDeps(
            turn=deps, run_id=run_id, question_is_delta=question_is_delta
        ),
        usage=usage,
        name="results_analyst",
        parent_id=parent_id,
        on_failure=lambda message: ResultsFailure(error=message),
        request_limit=RESULTS_REQUEST_LIMIT,
    )
