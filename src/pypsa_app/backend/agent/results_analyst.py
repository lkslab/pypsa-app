"""The results analyst: a nested agent that reads a settled scenario set and charts it.

The consultant never reads a solved network or draws a result chart
itself. It hands the settled submission's run id to the analyst, which
reads where each scenario's network landed (its record, what the chart
sources read), renders each results chart from a chart source
(`create_chart`: the app extracts the numbers and lays the chart out),
reads the numbers behind them with `network_statistics`, and returns the
charts, each with a headline and a gist, and the headline numbers. The
consultant relays the numbers and offers the charts for the Project report.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
tool call forwarded to the outer stream tagged "results_analyst". Each
rendered chart also goes out as a live `chart` chip.
"""

from dataclasses import dataclass, field
from pathlib import PurePosixPath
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
from pypsa_app.backend.agent.workdir import (
    get_run_status_impl,
    list_networks_impl,
    network_statistics_impl,
    query_network_impl,
)

# The instruction text lives in the context tree, `agents/results_analyst.md`.
_RESULTS_METHOD = TREE.nested("results_analyst").body

RESULTS_INSTRUCTIONS = _RESULTS_METHOD

# get_scenarios, a sources listing, then per chart a render with a retry,
# four charts, a statistics call per headline number and a free-form
# fig-extra to spare.
RESULTS_REQUEST_LIMIT = TREE.nested("results_analyst").request_limit

# A run's network file converts to a record next to it (`kernel.workdir`).
_RECORD_SUFFIX = ".record"


class ResultFigure(BaseModel):
    """One rendered results chart and the anchor it belongs at."""

    # fig-result, fig-capacity-map, fig-energy-flows, fig-dispatch-weeks, or
    # fig-extra for a chart the user asked for after the series.
    anchor: str
    # The `::chart{...}` line that embeds the chart, as create_chart returned it.
    directive: str
    title: str = ""
    caption: str = ""
    # What the Project report shows above the chart: the finding in plain words, and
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
    # The network file the run wrote, checkout-relative.
    network_path: str | None = None
    # Its record, what create_chart and network_statistics read; None until
    # the app has converted the file.
    record_path: str | None = None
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

    @property
    def record_paths(self) -> list[str]:
        return [s.record_path for s in self.scenarios.values() if s.record_path]


results_agent: Agent[ResultsDeps, ResultsBrief | ResultsFailure] = Agent(
    deps_type=ResultsDeps,
    output_type=(ResultsBrief, ResultsFailure),
    instructions=RESULTS_INSTRUCTIONS,
)

_CALL_GET_SCENARIOS = "Call get_scenarios first: the set's networks are not known."


def record_path_for(network_path: str) -> str:
    """The record a run's network file converts to, next to it."""
    return PurePosixPath(network_path).with_suffix(_RECORD_SUFFIX).as_posix()


@effects.tool(results_agent, touches=frozenset())
async def get_scenarios(ctx: RunContext[ResultsDeps]) -> dict[str, Any]:
    """Every scenario of the set with its verdict and its network's record
    path (what create_chart and network_statistics take), and which one is
    primary. Call it first."""
    deps = ctx.deps
    status = await get_run_status_impl(deps.turn, deps.run_id)
    # A status always carries run_id; the impl's failure dict never does. The
    # status's own `error` key is the workflow-level failure message, null on
    # a completed run, so its presence says nothing about the fetch.
    if "run_id" not in status:
        return {"error": f"{deps.run_id}: {status.get('error')}"}
    try:
        listed = await list_networks_impl(deps.turn)
    except Exception as e:  # noqa: BLE001 reported to the model, which decides
        return {"error": f"Could not list the project's networks: {e}"}
    ready = {
        str(raw.get("path")) for raw in listed if raw.get("state", "ready") == "ready"
    }
    not_ready: list[str] = []
    for raw in status.get("scenarios") or []:
        network_path = raw.get("network_path")
        record = record_path_for(network_path) if network_path else None
        entry = ScenarioInSet(
            name=str(raw.get("name") or "study"),
            verdict=raw.get("verdict"),
            network_path=network_path,
            record_path=record if record in ready else None,
            findings=[
                f"{f.get('code')}: {f.get('msg')}"
                for f in raw.get("findings") or []
                if isinstance(f, dict)
            ],
        )
        deps.scenarios[entry.name] = entry
        if entry.record_path is None:
            not_ready.append(
                f"{entry.name}: no network yet"
                if network_path is None
                else f"{entry.name}: {record} is not a ready record yet"
            )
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


@effects.tool(results_agent, touches=frozenset())
async def list_chart_sources(ctx: RunContext[ResultsDeps]) -> dict[str, Any]:
    """Every chart source: its description, the forms it draws (how many
    networks each takes, whether it needs a time axis) and its query schema.
    Read a source's query_schema before filling create_chart's query."""
    return await list_chart_sources_impl(ctx.deps.turn)


@effects.tool(results_agent, touches=frozenset(), retries=2)
async def create_chart(  # noqa: PLR0913, PLR0917 the model passes keywords
    ctx: RunContext[ResultsDeps],
    source: str,
    networks: list[str],
    name: str,
    title: str,
    caption: str = "",
    query: dict[str, Any] | None = None,
    form: str | None = None,
    facet: str | None = None,
) -> dict[str, Any]:
    """Render one results chart from a source and store nothing: the
    result's `directive` is the whole chart.

    `source` is one of list_chart_sources; `networks` the scenarios' record
    paths from get_scenarios, in scenario order; `query` the source's
    parameters (a statistics metric and its options); `form` the visual
    form (the source's own when omitted); `facet` "network" to split a
    statistics chart into one panel per scenario. `name` is the anchor
    (fig-result, fig-capacity-map, fig-energy-flows, fig-dispatch-weeks or
    fig-extra), `title` the chart's heading, `caption` one line naming the
    scenario(s) and the quantity. Returns the `::chart{...}` directive, the
    title and a lint (the encoding resolved, series_count, notes); a refusal
    names what to change. Calling again under the same anchor replaces the
    earlier chart.
    """
    deps = ctx.deps
    if not deps.scenarios:
        return {"error": _CALL_GET_SCENARIOS}
    unknown = [p for p in networks if p not in deps.record_paths]
    if unknown:
        return {
            "error": f"{', '.join(unknown)} is not a ready record of this set; "
            "use the record paths get_scenarios lists"
        }
    result = await create_chart_impl(
        deps.turn, source, networks, query=query, form=form, facet=facet
    )
    if "error" in result:
        return result
    return {**result, "anchor": name, "caption": caption, "heading": title}


# The most networks one statistics call takes (`MAX_AGENT_STATISTICS_NETWORKS`).
_STATISTICS_NETWORKS = 4


@effects.tool(results_agent, touches=frozenset(), retries=1)
async def network_statistics(
    ctx: RunContext[ResultsDeps],
    specs: list[dict[str, Any]],
    network_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Compute pypsa statistics over the scenarios' records, the numbers
    behind a chart and the headline numbers.

    `specs` are `{"key", "statistic", "parameters", "resample", "drop",
    "groups"}` entries: statistic one of installed_capacity,
    optimal_capacity, expanded_capacity, capex, opex, system_cost, supply,
    withdrawal, energy_balance, curtailment, capacity_factor, market_value,
    prices, revenue, transmission (the n.statistics method), parameters its
    keyword arguments (groupby="carrier", bus_carrier="AC",
    aggregate_time=False for a per-snapshot series, nice_names=False),
    resample a pandas rule ("D", "3h") for a per-snapshot statistic. `drop`
    lists carriers whose rows to leave out; `groups` sums the rows by
    carrier into named groups. `network_paths` narrows the set; absent, the
    whole set up to four records, else the primary alone. Answers per key
    with {"ok": the frame as {"index", "columns", "data", "carriers"},
    "profile", "notes"} or an error saying what to change. Over several
    records the frame's network level is each scenario's label (its folder,
    `shipped-pathway`), and "networks" maps every label to its record path:
    read which number is whose from there, never from the order.
    """
    deps = ctx.deps
    if not deps.scenarios:
        return {"error": _CALL_GET_SCENARIOS}
    records = deps.record_paths
    if not records:
        return {"error": "no scenario of the set has a ready record"}
    primary = deps.scenarios.get(deps.primary or "") if deps.primary else None
    fallback = primary.record_path if primary and primary.record_path else records[0]
    paths = network_paths or (
        records if len(records) <= _STATISTICS_NETWORKS else [fallback]
    )
    return await network_statistics_impl(deps.turn, paths, specs)


@effects.tool(results_agent, touches=frozenset(), retries=1)
async def query_network(
    ctx: RunContext[ResultsDeps], path: str, sql: str
) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a scenario's record, for a number
    no statistic carries (a CO2 cap's constant and shadow price on the
    static_GlobalConstraint view). `path` is a record path from
    get_scenarios."""
    if not ctx.deps.scenarios:
        return {"error": _CALL_GET_SCENARIOS}
    return await query_network_impl(ctx.deps.turn, path, sql)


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
