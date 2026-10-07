"""The results analyst: a nested agent that reads a settled scenario set and charts it.

The consultant never reads a solved network or draws a result figure
itself. It hands the settled submission's run id to the analyst, which
reads where each scenario's network landed, computes the numbers with pypsa
in the checkout, has the app draw each results chart (or writes one as a
`figure.json`, the chart contract the figure guide describes) and stores it
as a project figure bundle under its anchor name, then returns the
figures, each with a headline and a gist, and the headline numbers. The
consultant relays the numbers and files the charts in Findings.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "results_analyst". Each drawn
chart also goes out as a live `custom-figure` chip.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import SPECS_HEADING, read_specs
from agent.context import TREE
from agent.deps import TurnDeps
from agent.figure_tools import attach_chart_impl
from agent.subagent import run_nested
from agent.workdir import (
    draw_figure_impl,
    get_run_status_impl,
    run_python_impl,
    write_file_impl,
)

# The instruction text lives in the context tree, `agents/results_analyst.md`.
_RESULTS_METHOD = TREE.nested("results_analyst").body

RESULTS_INSTRUCTIONS = _RESULTS_METHOD + "\n" + TREE.render("figure-guide") + "\n"

# get_scenarios, then per chart a script and a draw, four charts, with a
# refused chart's re-draw and a free-form fig-extra's write and attach to spare.
RESULTS_REQUEST_LIMIT = TREE.nested("results_analyst").request_limit

# The chart file the analyst writes, checkout-relative.
CHART_DIR = ".pypsa-app/charts"


class ResultFigure(BaseModel):
    """One drawn results chart and the anchor it belongs at."""

    # fig-result, fig-capacity-map, fig-energy-flows, fig-dispatch-weeks, or
    # fig-extra for a chart the user asked for after the series.
    anchor: str
    figure_id: str
    # The `::figure{id="..."}` line that embeds the chart.
    directive: str = ""
    caption: str
    # What Findings shows above the chart: the finding in plain words, and
    # the clause with the number behind it.
    headline: str = ""
    gist: str = ""
    numbers: dict[str, Any] = Field(default_factory=dict)


class ResultsBrief(BaseModel):
    """A settled set's charts and numbers, for the consultant's Results."""

    run_id: str
    primary_scenario: str
    scenarios: list[str] = Field(default_factory=list)
    figures: list[ResultFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class ResultsFailure(BaseModel):
    """The primary scenario's network could not be found or nothing was charted."""

    error: str


class ScenarioInSet(BaseModel):
    """One scenario of the set, as get_scenarios reports it."""

    name: str
    verdict: str | None = None
    network_path: str | None = None
    # The settlement's warn and fail lines on this scenario, "code: msg":
    # a cap that did not bind, a change that did not land, a scenario
    # solved like the reference.
    findings: list[str] = Field(default_factory=list)


@dataclass
class ResultsDeps:
    turn: TurnDeps
    # The one run that carried the settled set.
    run_id: str
    # The scenario the question is about; None means the reference, the
    # first of the set. The single-scenario charts read it.
    primary: str | None
    # Filled by get_scenarios, in scenario order.
    scenarios: dict[str, ScenarioInSet] = field(default_factory=dict)


results_agent: Agent[ResultsDeps, ResultsBrief | ResultsFailure] = Agent(
    deps_type=ResultsDeps,
    output_type=(ResultsBrief, ResultsFailure),
    instructions=RESULTS_INSTRUCTIONS,
)


@results_agent.tool
async def get_scenarios(ctx: RunContext[ResultsDeps]) -> dict[str, Any]:
    """Every scenario of the set with its verdict and network, and which
    one is primary. Call it first."""
    deps = ctx.deps
    status = await get_run_status_impl(deps.turn, deps.run_id)
    # A status always carries run_id; the impl's failure dict never does. The
    # status's own `error` key is the workflow-level failure message, null on
    # a completed run, so its presence says nothing about the fetch.
    if "run_id" not in status:
        return {"error": f"{deps.run_id}: {status.get('error')}"}
    not_ready: list[str] = []
    for raw in status.get("scenarios") or []:
        entry = ScenarioInSet(
            name=str(raw.get("name") or "study"),
            verdict=raw.get("verdict"),
            network_path=raw.get("network_path"),
            findings=[
                f"{f.get('code')}: {f.get('msg')}"
                for f in raw.get("findings") or []
                if isinstance(f, dict)
            ],
        )
        deps.scenarios[entry.name] = entry
        if entry.network_path is None:
            not_ready.append(f"{entry.name}: no network yet")
    names = list(deps.scenarios)
    reference = names[0] if names else None
    return {
        "run_id": deps.run_id,
        "status": status.get("status"),
        "scenarios": [entry.model_dump() for entry in deps.scenarios.values()],
        "primary": deps.primary or reference,
        "reference": reference,
        "not_ready": not_ready,
    }


@results_agent.tool
async def run_python(ctx: RunContext[ResultsDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the checkout, pypsa available; returns stdout,
    stderr and the exit code. Print one compact JSON object of the numbers a
    chart needs, nothing larger."""
    if not ctx.deps.scenarios:
        return {"error": "Call get_scenarios first: the set's networks are not known."}
    return await run_python_impl(ctx.deps.turn, script)


@results_agent.tool
async def write_file(
    ctx: RunContext[ResultsDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a chart's figure.json in the checkout, under .pypsa-app/charts/."""
    return await write_file_impl(
        ctx.deps.turn, path, content, app_prefix=".pypsa-app/charts/"
    )


@results_agent.tool(retries=2)
async def draw_figure(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[ResultsDeps],
    kind: str,
    data: dict[str, Any],
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
    regions_file: str | None = None,
) -> dict[str, Any]:
    """Have the app draw a standard chart from numbers and store it under its anchor.

    `kind` is grouped_bars, stacked_bars, cost_breakdown, cost_treemap,
    energy_balance, sankey, capacity_map, conversion_graph,
    emission_pathways, duration_curves or time_series; `data` the kind's
    payload as the instructions describe; `name` the anchor, `title` the
    chart's heading. A refused call says what to fix. Pass the `figure_id`
    of a prior draw to replace it in place, and `regions_file` (a GeoJSON
    under .pypsa-app/charts/) for a capacity map's regions. Returns the
    figure's id and its `::figure` directive.
    """
    deps = ctx.deps
    result = await draw_figure_impl(
        deps.turn,
        kind=kind,
        data=data,
        name=name,
        title=title,
        caption=caption,
        figure_id=figure_id,
        regions_file=regions_file,
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("custom-figure", result))
    return result


@results_agent.tool(retries=2)
async def attach_figure(
    ctx: RunContext[ResultsDeps],
    path: str,
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Store a written figure.json as a project figure under its anchor name.

    `name` is the anchor (fig-result, fig-capacity-map, fig-energy-flows,
    fig-dispatch-weeks, or fig-extra), `title` the chart's heading. A
    rejected chart lists every finding with its JSON path and the fix;
    rewrite the file and attach again, passing the `figure_id` of a prior
    attach to replace it in place. Returns the figure's id and its
    `::figure` directive.
    """
    deps = ctx.deps
    result = await attach_chart_impl(deps.turn, path, name, title, caption, figure_id)
    # The outer loop fires figure chips only for the outer agent's own tool
    # calls; a nested draw announces its own so the chart shows live.
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("custom-figure", result))
    return result


async def run_results_analyst(
    deps: TurnDeps,
    *,
    run_id: str,
    primary: str | None = None,
    request: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ResultsBrief | ResultsFailure:
    """Chart one settled set's results, returning the brief or why not."""
    if not run_id:
        return ResultsFailure(error="no run id given")
    lines = [
        f"Settled set: run {run_id}, every scenario in one run",
        f"Primary scenario: {primary or 'the reference, the first of the set'}",
    ]
    if request:
        lines.append(f"Request: {request.strip()}")
    specs = await read_specs(deps, reader="results analyst")
    lines.append("")
    lines.append(SPECS_HEADING)
    lines.append(
        specs
        if specs is not None
        else "no specs readable; chart optimised capacity and say so in gaps"
    )
    return await run_nested(
        results_agent,
        "\n".join(lines),
        deps=deps,
        nested_deps=ResultsDeps(turn=deps, run_id=run_id, primary=primary),
        usage=usage,
        name="results_analyst",
        parent_id=parent_id,
        on_failure=lambda message: ResultsFailure(error=message),
        request_limit=RESULTS_REQUEST_LIMIT,
    )
