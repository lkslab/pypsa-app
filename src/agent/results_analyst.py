"""The results analyst: a nested agent that reads a settled scenario set and charts it.

The consultant never reads a solved network or draws a result figure
itself. It hands the settled submission's run ids to the analyst, which
reads where each run's network landed, computes the numbers with pypsa in
the checkout, writes each results chart as a `figure.json` (the chart
contract the figure guide describes) and attaches it under its report
anchor, then returns the figures, the headline numbers and draft Results
bullets. The consultant relays the numbers; the report writer picks the
charts up by the anchor names they were attached under.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "results_analyst". Each
attached chart also goes out as a live `figure` chip.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.figure_guide import FIGURE_GUIDE
from agent.subagent import run_nested
from agent.workdir import (
    attach_figure_impl,
    get_run_status_impl,
    run_python_impl,
    write_file_impl,
)

_RESULTS_METHOD = """\
You chart the results of one settled scenario set and return a typed
brief. You never talk to the user and never write the report; the
consultant relays your numbers and the report writer embeds your charts.

Call get_runs first: it lists every run of the set with its scenario,
status and solved network (a path relative to the checkout), and names the
primary run, the one the question is about, and the reference run, the
first of the set. A run without a network goes into gaps; if the primary
has none, return ResultsFailure.

Numbers come from the networks, never from memory: run_python runs a
script in the checkout with pypsa available. Load a network with
pypsa.Network(path), read n.statistics (optimal_capacity, installed_capacity,
energy_balance, supply, capex and opex, and n.snapshot_weightings for
totals), and print one compact JSON object of exactly what a chart needs,
in GW, TWh, bn EUR and Mt CO2, rounded to two decimals. Keep printed
output small: aggregate before printing, never print a whole time series
longer than a few hundred rows.

Then write each chart as a figure.json under .pypsa-app/charts/<anchor>.json
with write_file, following the figure guide below, and attach it with
attach_figure, name set to the anchor exactly, one line of caption naming
the scenario(s) and the quantity. The four results charts, in this order:
1. fig-result: with more than one run, the scenario comparison, grouped
   bars per carrier with one series per scenario in scenario order, of
   the quantity the question asks (optimised capacity unless it asks for
   energy, cost or emissions); with one run, the chart that answers the
   question on it.
2. fig-capacity-map: the primary run's optimised fleet, stacked bars of
   optimal capacity by carrier per region (the bus's country or its name).
3. fig-energy-flows: the primary run's energy balance as a sankey, supply
   carriers on the left, demand and losses on the right, links in TWh.
4. fig-dispatch-weeks: the primary run's dispatch, a stacked area of
   supply by carrier over the snapshots (every snapshot when there are a
   few hundred at most, else one representative week) with a slider.
When the prompt carries a request instead, draw that one chart at anchor
fig-extra and skip the series. A chart that is rejected twice or whose
numbers cannot be computed is reported in gaps, not faked.

headline_numbers holds the figures your scripts printed, keyed plainly;
with several scenarios, lead with the deltas against the reference
scenario, named. draft_bullets are three to six plain-language bullets,
each one number or comparison, under twenty words, for the Results
section. plain_summary is two to four sentences for a lay reader.
"""

RESULTS_INSTRUCTIONS = _RESULTS_METHOD + "\n" + FIGURE_GUIDE

# get_runs, then per chart a script, a write and an attach, four charts, with
# a rejected chart's rewrite and re-attach to spare.
RESULTS_REQUEST_LIMIT = 24

# The chart file the analyst writes, checkout-relative.
CHART_DIR = ".pypsa-app/charts"


class ResultFigure(BaseModel):
    """One attached results chart and the anchor it belongs at."""

    # fig-result, fig-capacity-map, fig-energy-flows, fig-dispatch-weeks, or
    # fig-extra for a chart the user asked for after the series.
    anchor: str
    figure_id: str
    caption: str
    numbers: dict[str, Any] = Field(default_factory=dict)


class ResultsBrief(BaseModel):
    """A settled set's charts and numbers, for the consultant's Results."""

    run_ids: list[str]
    primary_run_id: str
    scenarios: list[str] = Field(default_factory=list)
    figures: list[ResultFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    draft_bullets: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class ResultsFailure(BaseModel):
    """The primary run's network could not be found or nothing was charted."""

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
    # The run the question is about; the single-run charts read it.
    primary: str
    # Filled by get_runs.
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
async def run_python(ctx: RunContext[ResultsDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the checkout, pypsa available; returns stdout,
    stderr and the exit code. Print one compact JSON object of the numbers a
    chart needs, nothing larger."""
    if not ctx.deps.runs:
        return {"error": "Call get_runs first: the set's networks are not known."}
    return await run_python_impl(ctx.deps.turn, script)


@results_agent.tool
async def write_file(
    ctx: RunContext[ResultsDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a chart's figure.json in the checkout, under .pypsa-app/charts/."""
    return await write_file_impl(ctx.deps.turn, path, content)


@results_agent.tool(retries=2)
async def attach_figure(
    ctx: RunContext[ResultsDeps],
    path: str,
    name: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Attach a written figure.json to the chat under its anchor name.

    `name` is the anchor (fig-result, fig-capacity-map, fig-energy-flows,
    fig-dispatch-weeks, or fig-extra). A rejected chart lists every finding
    with its JSON path and the fix; rewrite the file and attach again,
    passing the `figure_id` of a prior attach to replace it in place.
    Returns the figure's id, the reference the report embeds.
    """
    deps = ctx.deps
    result = await attach_figure_impl(deps.turn, path, name, caption, figure_id)
    # The outer loop fires figure chips only for the outer agent's own
    # attach calls; a nested attach announces its own so the chart shows live.
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("figure", result))
    return result


async def run_results_analyst(
    deps: TurnDeps,
    *,
    run_ids: list[str],
    primary: str | None = None,
    request: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ResultsBrief | ResultsFailure:
    """Chart one settled set's results, returning the brief or why not."""
    if not run_ids:
        return ResultsFailure(error="no run ids given")
    primary_run = primary or run_ids[0]
    lines = [
        "Settled set, in scenario order: " + ", ".join(run_ids),
        f"Primary run: {primary_run}",
    ]
    if request:
        lines.append(f"Request: {request.strip()}")
    return await run_nested(
        results_agent,
        "\n".join(lines),
        deps=deps,
        nested_deps=ResultsDeps(turn=deps, run_ids=list(run_ids), primary=primary_run),
        usage=usage,
        name="results_analyst",
        parent_id=parent_id,
        on_failure=lambda message: ResultsFailure(error=message),
        request_limit=RESULTS_REQUEST_LIMIT,
    )
