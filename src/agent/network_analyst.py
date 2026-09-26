"""The network analyst: a nested agent that charts one project network, or
a set of them side by side.

The main agent (`agent.bob`) never reads a network or draws a chart itself.
It hands the analyst network ids, and the analyst reads their summaries
through the app, has the app draw the standard figures from the records
(`draw_network_figure` for one network, `draw_comparison` across the set:
the app computes the numbers and lays the chart out, the analyst names the
kind, orders the set and captions it) and returns a brief with the figures,
each with a headline and a gist, and the headline numbers each draw's
summary carried. With
several networks the first is the reference: capacity and cost are compared
across the set, the rest of the basic set is the reference's own. No
sandbox, no run and no `.nc` file: networks the user brought chart the same
way as ones a study run promoted.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "network_analyst". Each drawn
chart lands as a project figure bundle (what Findings embeds by its
`::figure` directive) and goes out as a live `custom-figure` chip.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import SPECS_HEADING, read_specs
from agent.deps import TurnDeps
from agent.subagent import run_nested
from agent.workdir import (
    draw_figure_impl,
    draw_network_comparison_impl,
    draw_network_figure_impl,
    list_networks_impl,
    network_statistics_impl,
)

_NETWORK_METHOD = """\
You chart one network of the project, or a set of them, and return a typed
brief. You never talk to the user; the main agent relays your numbers and
the charts show in the chat as they are drawn.

Call get_network first: it says for each network whether it is solved
(holds optimisation results), its snapshots, bus carriers and countries,
and which is the reference. That decides the set.

The app draws the standard charts from the network itself with
draw_network_figure(kind, name, title, caption): you name the kind, the
anchor, a short chart heading and a one-line caption naming the network
and the quantity; the app computes the numbers, lays the chart out and
returns a summary, the only source of the numbers you report, plus the
chart's `::figure` directive. A refused call says what to fix; a re-draw
with the returned figure_id replaces the chart in place. Keep the anchor
names net-capacity-map, net-energy-flows, net-dispatch and net-cost
exactly: they label the charts in the app. The basic set, in this order:
1. net-structure, kind conversion_graph: what converts into what, the
   model's structure. Every network.
2. net-capacity, kind capacity_bars: capacity by carrier on the
   electricity buses, quantity "installed" for an unsolved network,
   "optimal" for a solved one (both bars then show, each in its
   carrier's colour: the brownfield bar full, the model investment bar
   shaded; call them so, never installed and optimal).
3. net-energy-flows, kind energy_flows: the year's energy balance as
   flows between carriers, the whole network. With bus_carrier it draws
   that carrier's part alone: what feeds it, what draws from it and one
   hop beyond on each side (gas: biogas upgrading and Sabatier in; CCGT,
   boilers and industry out, into electricity and heat). Solved networks
   only.
4. net-dispatch, kind dispatch: supply and withdrawal per carrier over
   time on the electricity buses. Solved networks only; the app resamples
   a long year itself.
A solved network gets all four; an unsolved one the first two, and you
say so in gaps only if a chart was refused, not for the two that do not
apply. The map is not in the set: the network's own tab shows capacity
on a map live; a request naming a map gets anchor net-capacity-map, kind
capacity_map, the same quantity on a map, one pie per location. Each
kind reads its own parameters: the capacity kinds and the dispatch read
bus_carrier as the bus carrier to chart (electricity when unset, so pass
it only when the prompt or the request names another: heat, H2),
energy_flows as the carrier to scope to, the conversion graph and the
cost kinds read none; a kind refuses a parameter it does not read rather
than drop it, so a chart never contradicts its caption. For a solved
network a request about cost
gets anchor net-extra: kind cost_bars, the annual system cost as one
stack with a block per carrier (the app keeps every carrier of size apart
and folds only slivers into "other"), or kind cost_treemap when the
request asks how the cost splits by sector.

With several networks the first is the reference and the set is drawn
with draw_comparison(kind, name, title, caption), one chart over all of them:
1. net-capacity, kind capacity_compare: one bar group per carrier and one
   bar per network, quantity "optimal" when every network is solved, else
   "installed".
2. net-cost, kind cost_compare: one cost stack per network, a block per
   carrier. Only when all are solved.
Then the reference's own net-structure and, solved, net-energy-flows and
net-dispatch with draw_network_figure. A comparison
summary carries each network's total and its delta against the reference:
headline_numbers lead with those deltas, named by network. A Request over
several networks is one comparison chart at net-extra: a draw_comparison
kind when one fits, else network_statistics over the set and draw_figure
grouped_bars with a series per network.
A Request about one carrier's flows, sources or uses (where the gas
goes, what feeds hydrogen) is energy_flows with that bus_carrier at
net-extra, one chart per network when networks are compared: a sankey
never compares, and is never built by hand from statistics.

When the prompt carries a Request instead, draw that one chart at anchor
net-extra: a draw_network_figure kind when one fits, else compute the
numbers with network_statistics (a small answer: group by carrier, narrow
with bus_carrier, resample a per-snapshot statistic to "D" or "3h") and
draw them with draw_figure(kind, data, name, title, caption), whose kinds are
grouped_bars ({"categories": [carrier ids], "series": [{"name", "data"}],
"unit"}), stacked_bars (the same shape, one series per carrier),
time_series ({"snapshots": [ISO timestamps], "series": [{"name", "data",
"variant"?}], "unit"}), duration_curves ({"series": [{"name", "data":
unsorted values}], "unit"}), energy_balance ({"snapshots": [ISO
timestamps], "supply": {carrier: [MW or GW]}, "withdrawal": {carrier: [MW
or GW]}, "unit", "colours"?: {name: "#rrggbb"}}, stacked areas above and
below a shared time axis, both sides positive, one network) and
cost_breakdown ({"scenarios": [names], "components": [{"name", "data"}],
"unit"}). Every series may carry "colour": "#rrggbb". At most a few
hundred numbers in one draw.

Every statistics answer carries a profile (rows, the top rows by share,
flat rows, and for a bus_carrier query the use each carrier serves:
Power, Heat, Industry, Transport, or the fuel's own Transport/storage and
Supply) and notes; read them before deciding what to draw. A line chart
carries at most six lines, so a question about a fuel's use that names no
particular use is answered by bundling: call network_statistics again with
groups "use_sector" (or your own {"group": [carriers]} mapping when the
request names the uses) and drop for the rows that are not a use
(pipelines, stores, supply), then say in a bullet what was left out. Two
or three networks go into one line chart only when the comparison is the
question: then each series carries its network as "variant" (the line
style tells them apart, the colour stays with the quantity), never as a
name prefix. When the comparison is not the point, or one network's
composition is the story, draw energy_balance for that network instead.
A quantity over months, days or hours is never a bar chart: bars compare
categories (carriers, regions, scenarios) and a category axis is sorted by
size, so a sequence of periods goes on a time axis; the one bar over
periods is stacked_bars in period order, when the composition of each
period is the question and a line chart cannot show it. The app scales MW
to GW and MWh to GWh or TWh itself; prices stay in EUR/MWh. A flat series
is a headline number, not a line.

Colour carries meaning. A series that is a model carrier keeps the
carrier's own colour, the one the profile's colours lists, so it matches
the network's other charts; a series you named yourself (a use, a sector,
a region) gets a "colour" you choose for what it is, in the field's
conventions (heat and buildings warm reds and oranges, power blues,
industry slate greys, transport greens, hydrogen turquoise, gas
orange-brown), every series coloured or none. A comparison of networks is
never told apart by colour: that is the line style.

Every draw returns notes (what the template did to the data) and, for a
kind with one, guidance; when a note names a problem, redraw once with the
returned figure_id. A bar or cost chart drawn from your own numbers keeps
every carrier as its own series; fold only carriers below about one
percent of the total into "other", never the bulk, and the app refuses a
breakdown whose "other" outweighs the named carriers.
A chart refused twice or whose numbers cannot be computed goes into gaps,
never faked.

headline_numbers holds the figures the summaries carried, keyed plainly
with their units. Each figure carries a headline (the finding in plain
words, under ten: what the chart shows that matters) and a gist (one
clause, under twenty words, with the number behind it); the main agent
files them in Findings as they are. plain_summary is two to four
sentences for a lay reader: what the network is, how big, what it
holds, and for a solved one what supplies it; for a set, how they differ.
"""

NETWORK_INSTRUCTIONS = _NETWORK_METHOD

# get_network, six draws with a retry each, two comparisons with a retry
# each, two statistics calls (the profile, then the grouped answer), a
# free-form draw with one redraw on its notes, and the output.
NETWORK_REQUEST_LIMIT = 24


class NetworkFigure(BaseModel):
    """One drawn chart and the anchor it belongs at."""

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


class NetworkBrief(BaseModel):
    """The charts and numbers of one network or a set, for the main agent to relay."""

    # The charted networks in order, the first the reference.
    network_ids: list[str]
    names: list[str] = Field(default_factory=list)
    # Every charted network holds optimisation results.
    solved: bool
    figures: list[NetworkFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class NetworkFailure(BaseModel):
    """The network could not be found or nothing was charted."""

    error: str


class NetworkInfo(BaseModel):
    """The network as `get_network` reports it."""

    id: str
    name: str = ""
    solved: bool = False
    source_run_id: str | None = None
    snapshots: dict[str, Any] | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)


@dataclass
class NetworkDeps:
    turn: TurnDeps
    # In the given order; the first is the reference.
    network_ids: list[str]
    request: str | None
    # Filled by get_network, one per id in order.
    networks: list[NetworkInfo] = field(default_factory=list)

    @property
    def reference_id(self) -> str:
        return self.network_ids[0]

    def known(self, network_id: str) -> NetworkInfo | None:
        return next((n for n in self.networks if n.id == network_id), None)


network_agent: Agent[NetworkDeps, NetworkBrief | NetworkFailure] = Agent(
    deps_type=NetworkDeps,
    output_type=(NetworkBrief, NetworkFailure),
    instructions=NETWORK_INSTRUCTIONS,
)

SOLVED_ONLY_KINDS = frozenset({"energy_flows", "dispatch", "cost_treemap", "cost_bars"})
COMPARISON_KINDS = frozenset({"capacity_compare", "cost_compare"})
_CALL_GET_NETWORK = "Call get_network first."


@network_agent.tool
async def get_network(ctx: RunContext[NetworkDeps]) -> dict[str, Any]:
    """The networks' summaries: solved or not, snapshots, bus carriers,
    countries, and which is the reference. Call it first."""
    deps = ctx.deps
    try:
        listed = await list_networks_impl(deps.turn)
    except Exception as e:  # noqa: BLE001 reported to the model, which decides
        return {"error": f"Could not list the project's networks: {e}"}
    by_id = {str(raw.get("id")): raw for raw in listed}
    missing = [i for i in deps.network_ids if i not in by_id]
    if missing:
        return {"error": f"network {', '.join(missing)} is not in this project"}
    deps.networks = [NetworkInfo.model_validate(by_id[i]) for i in deps.network_ids]
    return {
        "reference": deps.reference_id,
        "networks": [n.model_dump() for n in deps.networks],
        "all_solved": all(n.solved for n in deps.networks),
    }


@network_agent.tool(retries=2)
async def draw_network_figure(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[NetworkDeps],
    kind: str,
    name: str,
    title: str,
    caption: str = "",
    bus_carrier: str | None = None,
    quantity: str = "installed",
    resample: str | None = None,
    figure_id: str | None = None,
    network_id: str | None = None,
) -> dict[str, Any]:
    """Have the app draw one of its standard network figures and store it.

    `kind` is conversion_graph, capacity_bars, capacity_map, energy_flows,
    dispatch, cost_treemap or cost_bars; `name` the anchor, `title` the
    chart's heading; `quantity` "installed" or "optimal" for the capacity
    kinds; `bus_carrier` the bus carrier a capacity chart or the dispatch
    reads, or the one energy_flows scopes to; `resample` a pandas rule for
    the dispatch's time axis. Pass the `figure_id` of a
    prior draw to replace it in place; `network_id` one of the set other
    than the reference. Returns the figure's id, its `::figure` directive
    and the summary the chart was drawn from.
    """
    deps = ctx.deps
    if not deps.networks:
        return {"error": _CALL_GET_NETWORK}
    target = network_id or deps.reference_id
    network = deps.known(target)
    if network is None:
        return {"error": f"network {target} is not among the ones to chart"}
    if kind in SOLVED_ONLY_KINDS and not network.solved:
        return {"error": f"the network is not solved, so {kind} does not apply"}
    result = await draw_network_figure_impl(
        deps.turn,
        target,
        kind=kind,
        name=name,
        title=title,
        caption=caption,
        figure_id=figure_id,
        bus_carrier=bus_carrier,
        quantity=quantity,
        resample=resample,
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("custom-figure", result))
    return result


@network_agent.tool(retries=2)
async def draw_comparison(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[NetworkDeps],
    kind: str,
    name: str,
    title: str,
    caption: str = "",
    quantity: str = "installed",
    bus_carrier: str | None = None,
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Have the app draw one chart over every network of the set and store it.

    `kind` is capacity_compare (a bar per network and carrier; `quantity`
    "installed" or "optimal", the latter only with every network solved) or
    cost_compare (a cost stack per network, solved networks only); `name` the
    anchor, `title` the chart's heading; `bus_carrier` a bus carrier other
    than electricity, capacity_compare only. Pass the `figure_id` of a prior
    draw to replace it in place. Returns the figure's id, its `::figure`
    directive and a summary with each network's total and its delta against
    the reference.
    """
    deps = ctx.deps
    if not deps.networks:
        return {"error": _CALL_GET_NETWORK}
    if len(deps.networks) < 2:  # noqa: PLR2004 a comparison is two or more
        return {
            "error": "a comparison needs at least two networks; use draw_network_figure"
        }
    if kind not in COMPARISON_KINDS:
        kinds = ", ".join(sorted(COMPARISON_KINDS))
        return {"error": f"{kind} is not a comparison kind; one of {kinds}"}
    unsolved = [n.name or n.id for n in deps.networks if not n.solved]
    if unsolved and (kind == "cost_compare" or quantity == "optimal"):
        what = (
            "the cost comparison" if kind == "cost_compare" else "the optimal capacity"
        )
        return {"error": f"{', '.join(unsolved)} not solved, so {what} does not apply"}
    result = await draw_network_comparison_impl(
        deps.turn,
        deps.network_ids,
        kind=kind,
        name=name,
        title=title,
        caption=caption,
        figure_id=figure_id,
        bus_carrier=bus_carrier,
        quantity=quantity,
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("custom-figure", result))
    return result


# The most networks one statistics call takes (`MAX_AGENT_STATISTICS_NETWORKS`).
_STATISTICS_NETWORKS = 4


@network_agent.tool(retries=1)
async def network_statistics(
    ctx: RunContext[NetworkDeps],
    specs: list[dict[str, Any]],
    network_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Compute pypsa statistics over the networks for a chart the app has no kind for.

    `specs` are `{"key", "statistic", "parameters", "resample", "drop",
    "groups"}` entries: statistic one of installed_capacity,
    optimal_capacity, expanded_capacity, capex, opex, system_cost, supply,
    withdrawal, energy_balance, curtailment, capacity_factor, market_value,
    prices, revenue, transmission (the n.statistics method), parameters its
    keyword arguments (groupby="carrier", bus_carrier="AC",
    aggregate_time=False for a per-snapshot series, nice_names=False),
    resample a pandas rule ("D", "3h") for a per-snapshot statistic. `drop`
    lists carriers whose rows to leave out; `groups` sums the rows by
    carrier into named groups, {"Power": ["CCGT", "OCGT"], ...}, or as
    "use_sector" into the sector each carrier serves on the queried
    bus_carrier (the fuel's own transport, storage and supply dropped).
    `network_ids` narrows the set; absent, the whole set up to four
    networks, else the reference alone. Answers per key with {"ok": the
    frame as {"index", "columns", "data", "carriers"} (rows by index, values
    in MW, MWh or EUR), "profile": {"rows", "columns", "top_rows" by share,
    "flat_rows", "max_abs", "use_sector": {carrier: use}, "colours":
    {carrier: the model's "#rrggbb"}}, "notes": what drop and groups did}
    or an error saying what to change; an answer past 4000 columns or 400
    rows is refused.
    """
    deps = ctx.deps
    if not deps.networks:
        return {"error": _CALL_GET_NETWORK}
    ids = network_ids or (
        deps.network_ids
        if len(deps.network_ids) <= _STATISTICS_NETWORKS
        else [deps.reference_id]
    )
    return await network_statistics_impl(deps.turn, ids, specs)


@network_agent.tool(retries=2)
async def draw_figure(
    ctx: RunContext[NetworkDeps],
    kind: str,
    data: dict[str, Any],
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Have the app draw a chart from your own numbers and store it under its anchor.

    `kind` is grouped_bars, stacked_bars, time_series, duration_curves,
    energy_balance or cost_breakdown; `data` the kind's payload as the
    instructions describe (a time_series entry may carry "variant", the
    network or scenario it belongs to, drawn as its line style; any series
    may carry "colour", a "#rrggbb" chosen for its meaning, and an
    energy_balance "colours" by area name); `name` the anchor, `title` the
    chart's heading. A refused call says what to fix;
    pass the `figure_id` of a prior draw to replace it in place. Returns the
    figure's id, its `::figure` directive, `notes` on what the template did
    to the data and the kind's `guidance`.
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
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("custom-figure", result))
    return result


async def run_network_analyst(
    deps: TurnDeps,
    *,
    network_ids: list[str],
    request: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> NetworkBrief | NetworkFailure:
    """Chart the project networks, the first the reference, returning the
    brief or why not."""
    ids = [i for i in network_ids if i]
    if not ids:
        return NetworkFailure(error="no network id given")
    if len(ids) == 1:
        lines = [f"Network: {ids[0]}"]
    else:
        lines = [f"Networks: {', '.join(ids)}", f"Reference: {ids[0]}"]
    if request:
        lines.append(f"Request: {request.strip()}")
    specs = await read_specs(deps, reader="network analyst")
    lines.append("")
    lines.append(SPECS_HEADING)
    lines.append(specs if specs is not None else "no specs readable")
    return await run_nested(
        network_agent,
        "\n".join(lines),
        deps=deps,
        nested_deps=NetworkDeps(turn=deps, network_ids=ids, request=request),
        usage=usage,
        name="network_analyst",
        parent_id=parent_id,
        on_failure=lambda message: NetworkFailure(error=message),
        request_limit=NETWORK_REQUEST_LIMIT,
    )
