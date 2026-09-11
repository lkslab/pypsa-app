"""The results analyst: a nested agent that renders a settled scenario set.

The consultant never chooses result figures itself. It hands the settled
submission's run ids to the analyst, which reads where each run's network
landed, renders the results series through the plotter (each figure's
source citing a run of the set, which the report contract requires), and
returns the figures with their report anchors, the headline numbers the
renders produced, and draft Results bullets. The consultant writes the
report from that brief.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
plot call forwarded to the outer stream tagged "results_analyst", and the
plotter's own calls under each of those. Each rendered figure also goes out
as a live `figure` chip.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.plot_tools import plot_impl
from agent.subagent import run_nested
from agent.workdir import get_run_status_impl

RESULTS_INSTRUCTIONS = """\
You render the results series for one settled scenario set and return a
typed brief. You never talk to the user and never write the report; the
consultant embeds your figures and writes the bullets from your numbers.

Call get_runs first: it lists every run of the set with its scenario,
status and network, and names the primary run, the one the question is
about. A run without a network goes into gaps; if the primary has none,
return ResultsFailure. Then render, with plot, one figure per call, each
at the anchor the report contract expects:
1. fig-result: with more than one run, compare_scenarios across the whole
   set in scenario order, capacity or energy as the question asks; with
   one run, the card that answers the question on it.
2. fig-energy-flows: energy_flows on the primary run.
3. fig-capacity-map: network_map with layer fleet and optimised true on
   the primary run.
4. fig-dispatch-weeks: dispatch_weeks on the primary run.
A single-run figure passes no reference unless the primary is not the
reference scenario, then the reference run is its reference so the
comparison mark shows. Name the card and its params in the request, and
pass the nearest card when the plotter should know it. A figure that
fails once is reported in gaps, not retried into another card.

Headline numbers come from the renders' numbers, never invented or read
off a picture; with several scenarios, lead with the deltas against the
reference scenario, named. draft_bullets are three to six plain-language
bullets, each one number or comparison, under twenty words, for the
Results section. plain_summary is two to four sentences for a lay reader.
"""

# The set, four renders with a retry each, the brief.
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
    """A settled set's figures and numbers, for the consultant's Results."""

    run_ids: list[str]
    primary_run_id: str
    scenarios: list[str] = Field(default_factory=list)
    figures: list[ResultFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    draft_bullets: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class ResultsFailure(BaseModel):
    """The primary run's network could not be found or nothing rendered."""

    error: str


class RunInSet(BaseModel):
    """One run of the set, as get_runs reports it."""

    run_id: str
    scenario: str
    status: str
    network_path: str | None = None


@dataclass
class ResultsDeps:
    turn: TurnDeps
    # The settled set in scenario order, the reference first.
    run_ids: list[str]
    # The run the question is about; the single-network figures render on it.
    primary: str
    # Filled by get_runs, read by plot.
    runs: dict[str, RunInSet] = field(default_factory=dict)


results_agent: Agent[ResultsDeps, ResultsBrief | ResultsFailure] = Agent(
    deps_type=ResultsDeps,
    output_type=(ResultsBrief, ResultsFailure),
    instructions=RESULTS_INSTRUCTIONS,
)


@results_agent.tool
async def get_runs(ctx: RunContext[ResultsDeps]) -> dict[str, Any]:
    """Every run of the set with its scenario, status and network, and which
    one is primary. Call it first."""
    deps = ctx.deps
    not_ready: list[str] = []
    for run_id in deps.run_ids:
        status = await get_run_status_impl(deps.turn, run_id)
        if "error" in status:
            not_ready.append(f"{run_id}: {status['error']}")
            continue
        entry = RunInSet(
            run_id=run_id,
            scenario=str(status.get("scenario") or run_id),
            status=str(status.get("status") or "unknown"),
            network_path=status.get("network_path"),
        )
        deps.runs[run_id] = entry
        if entry.network_path is None:
            not_ready.append(f"{run_id} ({entry.scenario}): no network yet")
    return {
        "runs": [run.model_dump() for run in deps.runs.values()],
        "primary": deps.primary,
        "reference": deps.run_ids[0] if deps.run_ids else None,
        "not_ready": not_ready,
    }


@results_agent.tool
async def plot(
    ctx: RunContext[ResultsDeps],
    request: str,
    runs: list[str] | None = None,
    reference: str | None = None,
    nearest_card: str | None = None,
) -> dict[str, Any]:
    """Render one figure on runs of the set.

    `runs` defaults to the primary run; several ids render a comparison
    card across them, the first the reference. `reference` adds one run's
    network as a single-run card's comparison. Returns the figure's id,
    caption, params and numbers, or {"error": ...}.
    """
    deps = ctx.deps
    if not deps.runs:
        return {"error": "Call get_runs first: the set's networks are not known."}
    chosen = runs or [deps.primary]
    for run_id in [*chosen, *([reference] if reference else [])]:
        entry = deps.runs.get(run_id)
        if entry is None:
            return {"error": f"{run_id} is not a run of this set."}
        if entry.network_path is None:
            return {"error": f"{run_id} ({entry.scenario}) has no network to draw."}
    result = await plot_impl(
        deps.turn,
        request=request,
        sources=chosen,
        reference=reference,
        labels=[deps.runs[run_id].scenario for run_id in chosen],
        nearest_card=nearest_card,
        usage=ctx.usage,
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
    run_ids: list[str],
    primary: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ResultsBrief | ResultsFailure:
    """Render one settled set's results series, returning the brief or why not."""
    if not run_ids:
        return ResultsFailure(error="no run ids given")
    primary_run = primary or run_ids[0]
    prompt = "\n".join(
        [
            "Settled set, in scenario order: " + ", ".join(run_ids),
            f"Primary run: {primary_run}",
        ]
    )
    return await run_nested(
        results_agent,
        prompt,
        deps=deps,
        nested_deps=ResultsDeps(turn=deps, run_ids=list(run_ids), primary=primary_run),
        usage=usage,
        name="results_analyst",
        parent_id=parent_id,
        on_failure=lambda message: ResultsFailure(error=message),
        request_limit=RESULTS_REQUEST_LIMIT,
    )
