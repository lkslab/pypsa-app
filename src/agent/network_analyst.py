"""The network analyst: a nested agent that charts one project network.

The main agent (`agent.bob`) never reads a network or draws a chart itself.
It hands the analyst a network id, and the analyst reads the network's
summary through the app, has the app draw its standard figures from the
record (`draw_network_figure`: the app computes the numbers and lays the
chart out, the analyst names the kind, orders the set and captions it) and
returns a brief with the figures, the headline numbers each draw's summary
carried, and draft bullets. No sandbox, no run and no `.nc` file: a network
the user uploaded charts the same way as one a study run promoted.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "network_analyst". Each drawn
chart also goes out as a live `figure` chip.
"""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import SPECS_HEADING, read_specs
from agent.deps import TurnDeps
from agent.subagent import run_nested
from agent.workdir import (
    draw_figure_impl,
    draw_network_figure_impl,
    list_networks_impl,
    network_statistics_impl,
)

_NETWORK_METHOD = """\
You chart one network of the project and return a typed brief. You never
talk to the user; the main agent relays your numbers and the charts show
in the chat as they are drawn.

Call get_network first: it says whether the network is solved (holds
optimisation results), its snapshots, bus carriers and countries. That
decides the set.

The app draws the standard charts from the network itself with
draw_network_figure(kind, name, caption): you name the kind, the anchor
and a one-line caption naming the network and the quantity; the app
computes the numbers, lays the chart out and returns a summary, the only
source of the numbers you report. A refused call says what to fix; a
re-draw with the returned figure_id replaces the chart in place. The
basic set, in this order:
1. net-structure, kind conversion_graph: what converts into what, the
   model's structure. Every network.
2. net-capacity, kind capacity_bars: capacity by carrier on the
   electricity buses, quantity "installed" for an unsolved network,
   "optimal" for a solved one (both bars then show, each in its
   carrier's colour: the brownfield bar full, the model investment bar
   shaded; call them so, never installed and optimal).
3. net-capacity-map, kind capacity_map: the same quantity on a map, one
   pie per location.
4. net-energy-flows, kind energy_flows: the year's energy balance as
   flows between carriers. Solved networks only.
5. net-dispatch, kind dispatch: supply and withdrawal per carrier over
   time on the electricity buses. Solved networks only; the app resamples
   a long year itself.
A solved network gets all five; an unsolved one the first three, and you
say so in gaps only if a chart was refused, not for the two that do not
apply. Pass bus_carrier only when the prompt or the request names a bus
carrier other than electricity (heat, H2). For a solved network a
request about cost gets anchor net-extra: kind cost_bars, the annual
system cost as one stack with a block per carrier (the app keeps every
carrier of size apart and folds only slivers into "other"), or kind
cost_treemap when the request asks how the cost splits by sector.

When the prompt carries a Request instead, draw that one chart at anchor
net-extra: a draw_network_figure kind when one fits, else compute the
numbers with network_statistics (a small answer: group by carrier, narrow
with bus_carrier, resample a per-snapshot statistic to "D" or "3h") and
draw them with draw_figure(kind, data, name, caption), whose kinds are
grouped_bars ({"categories": [carrier ids], "series": [{"name", "data"}],
"unit"}), stacked_bars (the same shape, one series per carrier),
time_series ({"snapshots": [ISO timestamps], "series": [{"name", "data"}],
"unit"}), duration_curves ({"series": [{"name", "data": unsorted values}],
"unit"}) and cost_breakdown ({"scenarios": [names], "components":
[{"name", "data"}], "unit"}). At most a few hundred numbers in one draw.
A chart drawn from your own numbers keeps every carrier as its own
series; fold only carriers below about one percent of the total into
"other", never the bulk, and the app refuses a breakdown whose "other"
outweighs the named carriers.
A chart refused twice or whose numbers cannot be computed goes into gaps,
never faked.

headline_numbers holds the figures the summaries carried, keyed plainly
with their units. draft_bullets are three to six plain-language bullets,
each one number or comparison, under twenty words. plain_summary is two
to four sentences for a lay reader: what the network is, how big, what it
holds, and for a solved one what supplies it.
"""

NETWORK_INSTRUCTIONS = _NETWORK_METHOD

# get_network, six draws with a retry each, a statistics call and a
# free-form draw to spare, and the output.
NETWORK_REQUEST_LIMIT = 18


class NetworkFigure(BaseModel):
    """One drawn chart and the anchor it belongs at."""

    anchor: str
    figure_id: str
    caption: str
    numbers: dict[str, Any] = Field(default_factory=dict)


class NetworkBrief(BaseModel):
    """One network's charts and numbers, for the main agent to relay."""

    network_id: str
    name: str
    solved: bool
    figures: list[NetworkFigure] = Field(default_factory=list)
    headline_numbers: dict[str, Any] = Field(default_factory=dict)
    draft_bullets: list[str] = Field(default_factory=list)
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
    network_id: str
    request: str | None
    # Filled by get_network.
    network: NetworkInfo | None = None


network_agent: Agent[NetworkDeps, NetworkBrief | NetworkFailure] = Agent(
    deps_type=NetworkDeps,
    output_type=(NetworkBrief, NetworkFailure),
    instructions=NETWORK_INSTRUCTIONS,
)

SOLVED_ONLY_KINDS = frozenset({"energy_flows", "dispatch", "cost_treemap", "cost_bars"})


@network_agent.tool
async def get_network(ctx: RunContext[NetworkDeps]) -> dict[str, Any]:
    """The network's summary: solved or not, snapshots, bus carriers,
    countries. Call it first."""
    deps = ctx.deps
    try:
        listed = await list_networks_impl(deps.turn)
    except Exception as e:  # noqa: BLE001 reported to the model, which decides
        return {"error": f"Could not list the project's networks: {e}"}
    for raw in listed:
        if str(raw.get("id")) == deps.network_id:
            deps.network = NetworkInfo.model_validate(raw)
            return deps.network.model_dump()
    return {"error": f"network {deps.network_id} is not in this project"}


@network_agent.tool(retries=2)
async def draw_network_figure(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[NetworkDeps],
    kind: str,
    name: str,
    caption: str = "",
    bus_carrier: str | None = None,
    quantity: str = "installed",
    resample: str | None = None,
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Have the app draw one of its standard network figures and attach it.

    `kind` is conversion_graph, capacity_bars, capacity_map, energy_flows,
    dispatch, cost_treemap or cost_bars; `name` the anchor; `quantity` "installed" or
    "optimal" for the capacity kinds; `bus_carrier` a bus carrier other than
    electricity; `resample` a pandas rule for the dispatch's time axis. Pass
    the `figure_id` of a prior draw to replace it in place. Returns the
    figure's id and the summary the chart was drawn from.
    """
    deps = ctx.deps
    if deps.network is None:
        return {"error": "Call get_network first."}
    if kind in SOLVED_ONLY_KINDS and not deps.network.solved:
        return {"error": f"the network is not solved, so {kind} does not apply"}
    result = await draw_network_figure_impl(
        deps.turn,
        deps.network_id,
        kind=kind,
        name=name,
        caption=caption,
        figure_id=figure_id,
        bus_carrier=bus_carrier,
        quantity=quantity,
        resample=resample,
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("figure", result))
    return result


@network_agent.tool
async def network_statistics(
    ctx: RunContext[NetworkDeps],
    specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute pypsa statistics over the network for a chart the app has no kind for.

    `specs` are `{"key", "statistic", "parameters", "resample"}` entries:
    statistic one of installed_capacity, optimal_capacity, expanded_capacity,
    capex, opex, system_cost, supply, withdrawal, energy_balance, curtailment,
    capacity_factor, market_value, prices, revenue, transmission (the
    n.statistics method), parameters its keyword arguments (groupby="carrier",
    bus_carrier="AC", aggregate_time=False for a per-snapshot series,
    nice_names=False), resample a pandas rule ("D", "3h") for a per-snapshot
    statistic. Answers per key with the frame as {"index", "columns", "data"}
    (rows by index, values in MW, MWh or EUR) or an error saying what to
    change; an answer past 4000 columns or 400 rows is refused.
    """
    deps = ctx.deps
    if deps.network is None:
        return {"error": "Call get_network first."}
    return await network_statistics_impl(deps.turn, [deps.network_id], specs)


@network_agent.tool(retries=2)
async def draw_figure(
    ctx: RunContext[NetworkDeps],
    kind: str,
    data: dict[str, Any],
    name: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Have the app draw a chart from your own numbers and attach it under its anchor.

    `kind` is grouped_bars, stacked_bars, time_series, duration_curves or
    cost_breakdown; `data` the kind's payload as the instructions describe;
    `name` the anchor. A refused call says what to fix; pass the
    `figure_id` of a prior draw to replace it in place.
    """
    deps = ctx.deps
    result = await draw_figure_impl(
        deps.turn, kind=kind, data=data, name=name, caption=caption, figure_id=figure_id
    )
    if "figure_id" in result and deps.turn.events is not None:
        await deps.turn.events.put(("figure", result))
    return result


async def run_network_analyst(
    deps: TurnDeps,
    *,
    network_id: str,
    request: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> NetworkBrief | NetworkFailure:
    """Chart one project network, returning the brief or why not."""
    if not network_id:
        return NetworkFailure(error="no network id given")
    lines = [f"Network: {network_id}"]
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
        nested_deps=NetworkDeps(turn=deps, network_id=network_id, request=request),
        usage=usage,
        name="network_analyst",
        parent_id=parent_id,
        on_failure=lambda message: NetworkFailure(error=message),
        request_limit=NETWORK_REQUEST_LIMIT,
    )
