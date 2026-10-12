"""The network analyst: a nested agent that charts one project network, or
a set of them side by side.

The main agent (Bob, `agents/bob.md`) never reads a network or draws a chart itself.
It hands the analyst network record paths, and the analyst reads their
summaries through the app, has the app draw the standard figures from the records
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
from agent.context import TREE
from agent.deps import TurnDeps
from agent.subagent import run_nested
from agent.workdir import (
    draw_figure_impl,
    draw_network_comparison_impl,
    draw_network_figure_impl,
    list_networks_impl,
    network_statistics_impl,
)

# The instruction text lives in the context tree, `agents/network_analyst.md`.
_NETWORK_METHOD = TREE.nested("network_analyst").body

NETWORK_INSTRUCTIONS = _NETWORK_METHOD

# get_network, six draws with a retry each, two comparisons with a retry
# each, two statistics calls (the profile, then the grouped answer), a
# free-form draw with one redraw on its notes, and the output.
NETWORK_REQUEST_LIMIT = TREE.nested("network_analyst").request_limit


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

    # The charted networks' record paths in order, the first the reference.
    network_paths: list[str]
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

    path: str
    name: str = ""
    solved: bool = False
    run_id: str | None = None
    snapshots: dict[str, Any] | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)


@dataclass
class NetworkDeps:
    turn: TurnDeps
    # In the given order; the first is the reference.
    network_paths: list[str]
    request: str | None
    # Filled by get_network, one per path in order.
    networks: list[NetworkInfo] = field(default_factory=list)

    @property
    def reference_path(self) -> str:
        return self.network_paths[0]

    def known(self, path: str) -> NetworkInfo | None:
        return next((n for n in self.networks if n.path == path), None)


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
    by_path = {str(raw.get("path")): raw for raw in listed}
    missing = [p for p in deps.network_paths if p not in by_path]
    if missing:
        return {"error": f"network {', '.join(missing)} is not in this project"}
    deps.networks = [NetworkInfo.model_validate(by_path[p]) for p in deps.network_paths]
    return {
        "reference": deps.reference_path,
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
    network_path: str | None = None,
) -> dict[str, Any]:
    """Have the app draw one of its standard network figures and store it.

    `kind` is conversion_graph, capacity_bars, capacity_map, energy_flows,
    dispatch, cost_treemap or cost_bars; `name` the anchor, `title` the
    chart's heading; `quantity` "installed" or "optimal" for the capacity
    kinds; `bus_carrier` the bus carrier a capacity chart or the dispatch
    reads, or the one energy_flows scopes to; `resample` a pandas rule for
    the dispatch's time axis. Pass the `figure_id` of a
    prior draw to replace it in place; `network_path` one of the set other
    than the reference. Returns the figure's id, its `::figure` directive
    and the summary the chart was drawn from.
    """
    deps = ctx.deps
    if not deps.networks:
        return {"error": _CALL_GET_NETWORK}
    target = network_path or deps.reference_path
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
    unsolved = [n.name or n.path for n in deps.networks if not n.solved]
    if unsolved and (kind == "cost_compare" or quantity == "optimal"):
        what = (
            "the cost comparison" if kind == "cost_compare" else "the optimal capacity"
        )
        return {"error": f"{', '.join(unsolved)} not solved, so {what} does not apply"}
    result = await draw_network_comparison_impl(
        deps.turn,
        deps.network_paths,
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
    network_paths: list[str] | None = None,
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
    `network_paths` narrows the set; absent, the whole set up to four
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
    paths = network_paths or (
        deps.network_paths
        if len(deps.network_paths) <= _STATISTICS_NETWORKS
        else [deps.reference_path]
    )
    return await network_statistics_impl(deps.turn, paths, specs)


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
    network_paths: list[str],
    request: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> NetworkBrief | NetworkFailure:
    """Chart the project networks, the first the reference, returning the
    brief or why not."""
    paths = [p for p in network_paths if p]
    if not paths:
        return NetworkFailure(error="no network path given")
    if len(paths) == 1:
        lines = [f"Network: {paths[0]}"]
    else:
        lines = [f"Networks: {', '.join(paths)}", f"Reference: {paths[0]}"]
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
        nested_deps=NetworkDeps(turn=deps, network_paths=paths, request=request),
        usage=usage,
        name="network_analyst",
        parent_id=parent_id,
        on_failure=lambda message: NetworkFailure(error=message),
        request_limit=NETWORK_REQUEST_LIMIT,
    )
