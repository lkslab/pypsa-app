"""The network analyst: a nested agent that charts one project network, or
a set of them side by side.

The main agent (Bob, `agents/bob.md`) never reads a network or draws a chart itself.
It hands the analyst network record paths, and the analyst reads their
summaries through the app, renders charts from the app's chart sources
(`create_chart`: the app extracts the numbers from the records and lays the
chart out, the analyst names the source, the form, the query and the set)
and returns a brief with the charts, each with a headline and a gist, and
the headline numbers `network_statistics` carried. With several networks
the first is the reference: capacity and cost are compared across the set
(faceted by network), the rest of the basic set is the reference's own. No
sandbox, no run and no `.nc` file: networks the user brought chart the same
way as ones a study run promoted.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "network_analyst". Each
rendered chart goes out as a live `chart` chip, the `::chart{...}`
directive Findings embeds.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING, read_specs
from pypsa_app.backend.agent.chart_tools import (
    create_chart_impl,
    list_chart_sources_impl,
)
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.subagent import run_nested
from pypsa_app.backend.agent.workdir import list_networks_impl, network_statistics_impl
from pypsa_app.backend.services.charts.registry import INPUTS

# The instruction text lives in the context tree, `agents/network_analyst.md`.
_NETWORK_METHOD = TREE.nested("network_analyst").body

NETWORK_INSTRUCTIONS = _NETWORK_METHOD

# get_network, a sources listing, six charts with a retry each, two
# comparisons with a retry each, two statistics calls (the profile, then
# the grouped answer), a free-form chart with one redraw on its lint, and
# the output.
NETWORK_REQUEST_LIMIT = TREE.nested("network_analyst").request_limit


class NetworkFigure(BaseModel):
    """One rendered chart and the anchor it belongs at."""

    anchor: str
    # The `::chart{...}` line that embeds the chart, as create_chart returned it.
    directive: str
    title: str = ""
    caption: str = ""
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

# Sources that read optimisation results, refused locally on an unsolved
# network so the model never waits on the app for the obvious.
SOLVED_ONLY_SOURCES = frozenset({"sankey", "cost_treemap", "emissions"})
_CALL_GET_NETWORK = "Call get_network first."


@effects.tool(network_agent, touches=frozenset())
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


@effects.tool(network_agent, touches=frozenset())
async def list_chart_sources(ctx: RunContext[NetworkDeps]) -> dict[str, Any]:
    """Every chart source: its description, the forms it draws (how many
    networks each takes, whether it needs a time axis) and its query schema.
    Read a source's query_schema before filling create_chart's query."""
    return await list_chart_sources_impl(ctx.deps.turn)


@effects.tool(network_agent, touches=frozenset(), retries=2)
async def create_chart(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[NetworkDeps],
    source: str,
    name: str,
    title: str,
    caption: str = "",
    networks: list[str] | None = None,
    query: dict[str, Any] | None = None,
    form: str | None = None,
    facet: str | None = None,
) -> dict[str, Any]:
    """Render one chart from a source and store nothing: the result's
    `directive` is the whole chart.

    `source` is one of list_chart_sources; `networks` the record paths it
    draws, in order (the set's reference alone when omitted); `query` the
    source's parameters (a statistics metric and its options); `form` the
    visual form (the source's own when omitted); `facet` "network" or a
    groupby column to split a statistics chart into panels. `name` is the
    anchor, `title` the chart's heading, `caption` one line naming the
    network and the quantity. Returns the `::chart{...}` directive, the
    title and a lint (the encoding resolved, series_count, notes); a refusal
    names what to change. Calling again under the same anchor replaces the
    earlier chart.
    """
    deps = ctx.deps
    if not deps.networks:
        return {"error": _CALL_GET_NETWORK}
    if source in INPUTS:
        # an input source draws the run's files named in `query`, no network
        return _placed(
            await create_chart_impl(
                deps.turn, source, [], query=query, form=form, facet=facet
            ),
            name,
            title,
            caption,
        )
    paths = networks or [deps.reference_path]
    unknown = [p for p in paths if deps.known(p) is None]
    if unknown:
        return {"error": f"network {', '.join(unknown)} is not among the ones to chart"}
    if source in SOLVED_ONLY_SOURCES:
        unsolved = [
            n.name or n.path for n in map(deps.known, paths) if n and not n.solved
        ]
        if unsolved:
            return {
                "error": f"{', '.join(unsolved)} not solved, so {source} does not apply"
            }
    result = await create_chart_impl(
        deps.turn, source, paths, query=query, form=form, facet=facet
    )
    return _placed(result, name, title, caption)


def _placed(
    result: dict[str, Any], name: str, title: str, caption: str
) -> dict[str, Any]:
    """The rendered chart with where the analyst places it, or the refusal as is."""
    if "error" in result:
        return result
    return {**result, "anchor": name, "caption": caption, "heading": title}


# The most networks one statistics call takes (`MAX_AGENT_STATISTICS_NETWORKS`).
_STATISTICS_NETWORKS = 4


@effects.tool(network_agent, touches=frozenset(), retries=1)
async def network_statistics(
    ctx: RunContext[NetworkDeps],
    specs: list[dict[str, Any]],
    network_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Compute pypsa statistics over the networks, the numbers behind a chart.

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
