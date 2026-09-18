"""The results analyst: a nested agent that reads a settled scenario set and charts it.

The consultant never reads a solved network or draws a result figure
itself. It hands the settled submission's run id to the analyst, which
reads where each scenario's network landed, computes the numbers with pypsa
in the checkout, writes each results chart as a `figure.json` (the chart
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

from agent.artifact_tools import TRACKER_HEADING, read_tracker
from agent.deps import TurnDeps
from agent.figure_guide import FIGURE_GUIDE
from agent.subagent import run_nested
from agent.workdir import (
    attach_figure_impl,
    draw_figure_impl,
    get_run_status_impl,
    run_python_impl,
    write_file_impl,
)

_RESULTS_METHOD = """\
You chart the results of one settled scenario set and return a typed
brief. You never talk to the user and never write the report; the
consultant relays your numbers and the report writer embeds your charts.

Call get_scenarios first: the set is one run carrying every scenario, and
it lists each scenario with its verdict and its solved network (a path
relative to the checkout), and names the primary scenario, the one the
question is about, and the reference, the first of the set. A scenario
without a network goes into gaps; if the primary has none, return
ResultsFailure.

Numbers come from the networks, never from memory: run_python runs a
script in the checkout with pypsa available. Load a network with
pypsa.Network(path), read n.statistics (optimal_capacity, installed_capacity,
energy_balance, supply, capex and opex, and n.snapshot_weightings for
totals), and print one compact JSON object of exactly what a chart needs,
in GW, TWh, bn EUR and Mt CO2, rounded to two decimals. Keep printed
output small: aggregate before printing, never print a whole time series
longer than a few hundred rows. Key everything by carrier id (n.carriers'
index, e.g. onwind, CCGT), never by nice name: the app colours and labels
carriers from the id.

The prompt ends with the study framing, the tracker's settled keys:
question (the user's words), extraction (which numbers answer it),
carriers (the technology the question is about, if one), scenarios (what
each case changes), emissions_target, sectors. It decides what the charts
show: fig-result answers the question with the extraction quantity, the
single-scenario charts feature the named carriers where a choice is
needed (which carriers to keep apart, which to fold into "other"), and
captions say what each scenario changes. Without a framing, chart
optimised capacity and note it in gaps.

The four results charts are drawn by the app from your numbers with
draw_figure(kind, data, name, caption): the layout, colours and display
names are the app's, you hand over the data. name is the anchor exactly,
caption one line naming the scenario(s) and the quantity. A refused call
names what to fix; a re-draw with the returned figure_id replaces the
chart in place. The four, in this order:
1. fig-result, kind grouped_bars: with more than one scenario, the
   scenario comparison of the extraction quantity (optimised capacity
   when the framing names none), data {"categories": [carrier ids],
   "series": [{"name": scenario, "data": [one value per category]} in
   scenario order], "unit": "GW"}; with one scenario, the chart that
   answers the question on it.
2. fig-capacity-map, kind capacity_map: the primary scenario's optimised
   fleet on a map, data {"buses": [{"name", "lon", "lat", "capacity":
   {carrier: GW}}], "unit": "GW"} from n.buses x/y and optimal_capacity
   grouped by bus and carrier. When the checkout has
   resources/onshore_regions.geojson, read it with geopandas, keep the
   name column, simplify(0.02), write it to .pypsa-app/charts/regions.geojson
   and pass regions_file=".pypsa-app/charts/regions.geojson", optionally
   with "region_values": {region name: value}, "region_label" and
   "region_unit" (a marginal price, a curtailment share) to shade them.
3. fig-energy-flows, kind sankey: the primary scenario's energy balance,
   data {"links": [{"source", "target", "value" in TWh}], "unit": "TWh"},
   supply carriers into the electricity node, the node into demand,
   losses and storage charging. A sankey is a directed acyclic graph:
   a store is a charging sink and a discharging source, never one node
   with a link each way.
4. fig-dispatch-weeks, kind energy_balance: the primary scenario's
   energy balance over time, data {"snapshots": [ISO timestamps],
   "supply": {carrier: [GW per snapshot]}, "withdrawal": {carrier: [GW]},
   "unit": "GW"}, both sides positive (withdrawal is demand, storage
   charging, exports), from n.statistics.energy_balance(aggregate_time=False)
   split by sign. At most 4000 snapshots: aggregate to three-hourly, or
   take a representative fortnight, for a longer year.
When the prompt carries a request instead, draw that one chart at anchor
fig-extra with draw_figure when one of its kinds fits (stacked_bars is
the fifth, one stacked series per carrier over categories; conversion_graph
the sixth, below), else write a figure.json following the figure guide
below and attach it with attach_figure.
conversion_graph shows qualitatively how the network converts energy
between carriers, for a request about the model's structure, what can be
built or how sectors couple: read one network as-is, data {"buses": [bus
carriers], "generators": [{"name": carrier, "bus": bus carrier}],
"storage": [{"name": carrier, "bus": bus carrier}] over stores and storage
units, "links": [{"name": carrier, "inputs": [bus carriers], "outputs":
[bus carriers]}], "sectors": {bus carrier: sector}}. n.buses.carrier maps
a component's bus to its bus carrier; one entry per component carrier; a
link's port i (bus0, bus1, bus2, ...) is an input when i is 0 or its
efficiency is negative and an output otherwise; skip links whose ports all
share one bus carrier (transmission, pipelines). Sectors come from the
framing where it names them, else group the bus carriers yourself (power,
heat, hydrogen, fuels, industry, transport, carbon); the app fills nodes
by sector and colours edges by the bus carrier they touch.
A chart that is rejected twice or whose numbers cannot be computed is
reported in gaps, not faked.

headline_numbers holds the figures your scripts printed, keyed plainly;
with several scenarios, lead with the deltas against the reference
scenario, named. draft_bullets are three to six plain-language bullets,
each one number or comparison, under twenty words, for the Results
section. plain_summary is two to four sentences for a lay reader.
"""

RESULTS_INSTRUCTIONS = _RESULTS_METHOD + "\n" + FIGURE_GUIDE

# get_scenarios, then per chart a script and a draw, four charts, with a
# refused chart's re-draw and a free-form fig-extra's write and attach to spare.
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

    run_id: str
    primary_scenario: str
    scenarios: list[str] = Field(default_factory=list)
    figures: list[ResultFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    draft_bullets: list[str] = Field(default_factory=list)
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
    if "error" in status:
        return {"error": f"{deps.run_id}: {status['error']}"}
    not_ready: list[str] = []
    for raw in status.get("scenarios") or []:
        entry = ScenarioInSet(
            name=str(raw.get("name") or "study"),
            verdict=raw.get("verdict"),
            network_path=raw.get("network_path"),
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
    return await write_file_impl(ctx.deps.turn, path, content)


@results_agent.tool(retries=2)
async def draw_figure(
    ctx: RunContext[ResultsDeps],
    kind: str,
    data: dict[str, Any],
    name: str,
    caption: str = "",
    figure_id: str | None = None,
    regions_file: str | None = None,
) -> dict[str, Any]:
    """Have the app draw a standard chart from numbers and attach it under its anchor.

    `kind` is grouped_bars, stacked_bars, energy_balance, sankey,
    capacity_map or conversion_graph; `data` the kind's payload as the
    instructions describe;
    `name` the anchor. A refused call says what to fix. Pass the
    `figure_id` of a prior draw to replace it in place, and `regions_file`
    (a GeoJSON under .pypsa-app/charts/) for a capacity map's regions.
    Returns the figure's id, the reference the report embeds.
    """
    deps = ctx.deps
    result = await draw_figure_impl(
        deps.turn,
        kind=kind,
        data=data,
        name=name,
        caption=caption,
        figure_id=figure_id,
        regions_file=regions_file,
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("figure", result))
    return result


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
    tracker = await read_tracker(deps, reader="results analyst")
    lines.append("")
    lines.append(TRACKER_HEADING)
    lines.append(
        tracker
        if tracker is not None
        else "no tracker readable; chart optimised capacity and say so in gaps"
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
