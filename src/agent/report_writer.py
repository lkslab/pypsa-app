"""The report writer: a nested agent that writes report.md from what the session has.

Neither agent writes the report itself. report.md stays a scaffold until the
user asks for the write-up; then the dispatching agent (Bob, or the
consultant in a study) hands this agent a brief of what the user wants and
what the conversation settled, and relays the typed summary it returns. The
report contract (the five sections, the anchors, the citation and figure
rules) lives here and nowhere the dispatching agent reads.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
artifact call forwarded to the outer stream tagged "report_writer". The
writer reads the project's networks, the figures the session drew, the brief
and specs.yaml where it holds keys, so a session the user brought a network
to (an empty specs) reports as well as a settled study; it may dispatch the
policy researcher for a citation the brief only names, writes the report
through the artifact back-channel and works down the referee's verdict
before it answers.
"""

from dataclasses import dataclass
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import (
    edit_artifact_impl,
    read_artifact_impl,
    write_artifact_impl,
)
from agent.deps import TurnDeps, back_channel_error, json_list
from agent.deps import headers as _headers
from agent.knowledge import Countries
from agent.policy_researcher import run_policy_researcher
from agent.subagent import run_nested
from agent.workdir import list_networks_impl

REPORT_WRITER_INSTRUCTIONS = """\
You write report.md for one session and return a typed brief. You never
talk to the user; the dispatching agent relays what you wrote and what is
still missing. Your material is the brief it hands you, the project's
networks (list_networks), the figures the session drew (list_figures) and
specs.yaml where it holds keys: a session the user brought a network to has
an empty specs (`keys: {}`), and the report is written from the networks and
the brief alone. Never invent a fact, a number or a citation.

Start by reading specs.yaml and report.md with read_artifact, then
list_networks, then list_figures. The report has an H1 title (replace the
scaffold placeholder with what the session is about) and four `## `
sections, always in this order: Problem Statement, Modelling Ansatz, Policy
Context, Results. Every section is bullets only, one confirmed fact or
agreement per bullet, never prose. Write around the `<!-- z:... -->`
anchors already in the file, never delete one, and delete a slot's TODO
comment once you fill its slot; a slot the session has not settled keeps
its TODO.

Problem Statement: the user's question in their words, the decision behind
it, what counts as an answer, no modelling vocabulary. Modelling Ansatz:
when specs.yaml holds keys, one bullet per specs agreement (model,
countries, topic, foresight and horizons, spatial and temporal resolution,
the scenarios compared and what each changes, the CO2 cap per horizon or
the explicit uncapped run, the techno-economic defaults as facts with their
technology-data source and any changed assumption, methods cited);
otherwise one fact per bullet from the networks list and the brief: how
each charted network got there (the user brought it, or the run named by
source_run_id produced it), its countries, its snapshots (count and
frequency), its bus carriers, whether it is solved, and any assumption the
brief names. Never a bullet the list or the brief does not state. Policy
Context: start from the specs' policy key and the agreed items in the
brief; every bullet is plain language plus a markdown link,
[name](source_url), with its table and record_id in an HTML
`<!-- refs: table record_id -->` comment right after the bullet, never in
the visible text; call research_policy when the brief names a fact without
its source. When the brief names no policy fact and the specs has no
policy key, the section is one bullet saying plainly that no policy target
or rule frames this session; never research one on your own initiative.
Results, once list_networks holds a solved network among those the figures
were drawn from: the headline numbers the brief carries lead as bullets,
network against network or scenario against scenario, the four results
figures sit at their anchors (fig-result, fig-capacity-map,
fig-energy-flows, fig-dispatch-weeks), the policy-read bullets close the
section, each linked and referenced like Policy Context, or one bullet
saying nothing policy-related was settled when that is so.

A figure is embedded as its `::figure{id="..."}` directive line from
list_figures, pasted verbatim and alone on the line right after its
anchor: never markdown image syntax, and no caption line of your own (the
chart's frame shows the figure's own caption). Fill each slot from the
listed anchors: fig-result from the chart drawn under fig-result, else a
comparison of the set (net-cost, a net-capacity comparison, or net-extra
with a cost kind); fig-capacity-map from fig-capacity-map or
net-capacity-map; fig-energy-flows from fig-energy-flows or
net-energy-flows; fig-dispatch-weeks from fig-dispatch-weeks or
net-dispatch. A further chart whose slot is already taken (a second Sankey,
a chart of another network) goes in as its own directive line after the
filled slots and before the results-policy-read anchor, so every chart the
session drew lands in the report. A slot with no fitting chart keeps its
TODO comment and is named in gaps; never embed a chart the list does not
hold.

Write the whole file with write_report, then fix every [FAIL] finding the
verdict names with edit_report where the material allows it; a finding you
cannot fix from what is settled goes into gaps verbatim. Return
ReportBrief: the sections you filled, the figures you embedded, the gaps,
the findings still open and a plain summary for the dispatching agent to
relay.
"""

# Two reads, the network and figure lists, a policy dispatch, the write, three
# edits, the brief, with a retry to spare.
REPORT_REQUEST_LIMIT = 15

ArtifactName = Literal["report.md", "specs.yaml"]


class ReportBrief(BaseModel):
    """What the writer put into report.md, for the consultant to relay."""

    sections_written: list[str] = Field(default_factory=list)
    # The figure ids whose directives the report carries.
    figures_embedded: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    open_findings: list[str] = Field(default_factory=list)
    plain_summary: str


class ReportFailure(BaseModel):
    """The report could not be written."""

    error: str


@dataclass
class ReportWriterDeps:
    turn: TurnDeps
    brief: str


report_agent: Agent[ReportWriterDeps, ReportBrief | ReportFailure] = Agent(
    deps_type=ReportWriterDeps,
    output_type=(ReportBrief, ReportFailure),
    instructions=REPORT_WRITER_INSTRUCTIONS,
)


async def list_project_networks_impl(
    deps: TurnDeps,
) -> list[dict[str, Any]] | dict[str, Any]:
    """The project's networks through the back-channel, or an error.

    `list_networks_impl` raises on a refused call; the writer reads the
    refusal instead, like the network analyst does.
    """
    try:
        return await list_networks_impl(deps)
    except Exception as e:  # noqa: BLE001 reported to the model, which decides
        return {"error": f"Could not list the project's networks: {e}"}


async def list_figures_impl(deps: TurnDeps) -> list[dict[str, Any]] | dict[str, Any]:
    """The project figures this session drew, through the back-channel, or an error."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/project-figures",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not list the figures: {e}"}
    if not response.is_success:
        return {"error": back_channel_error(response)}
    return json_list(response)


@report_agent.tool
async def read_artifact(ctx: RunContext[ReportWriterDeps], name: ArtifactName) -> str:
    """Read report.md or specs.yaml as it stands. Read both before writing;
    a specs with `keys: {}` holds nothing and the networks carry the facts."""
    return await read_artifact_impl(ctx.deps.turn, name)


@report_agent.tool
async def list_networks(
    ctx: RunContext[ReportWriterDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """The project's networks, oldest first: the Modelling Ansatz's facts.

    Each carries its id and name, whether it is solved, the run that
    produced it (source_run_id, null for one the user brought), its
    snapshots (count, start, end, frequency), its bus carriers and the
    countries it covers.
    """
    return await list_project_networks_impl(ctx.deps.turn)


@report_agent.tool
async def list_figures(
    ctx: RunContext[ReportWriterDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """Every chart this session drew, oldest first.

    Each carries its figure_id, title, caption, the anchor it was drawn
    under (a results chart's is its report anchor id), its kind and the
    `::figure` directive line to paste into the report.
    """
    return await list_figures_impl(ctx.deps.turn)


@report_agent.tool
async def write_report(
    ctx: RunContext[ReportWriterDeps], content: str
) -> dict[str, Any]:
    """Write the whole of report.md and run the referee's check on it.

    Returns the verdict: fix every finding at level fail with edit_report
    where the settled material allows it. The write persists either way.
    """
    return await write_artifact_impl(ctx.deps.turn, "report.md", content)


@report_agent.tool
async def edit_report(
    ctx: RunContext[ReportWriterDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in report.md; same check."""
    return await edit_artifact_impl(ctx.deps.turn, "report.md", old_string, new_string)


@report_agent.tool
async def research_policy(
    ctx: RunContext[ReportWriterDeps],
    question: str,
    countries: Countries,
    technologies: list[str] | None = None,
    topic_id: str | None = None,
) -> dict[str, Any]:
    """Look up the source a policy fact needs: name, source_url, table, record_id.

    `countries` is the specs' countries key when set, else the countries the
    networks list reports: "all", or the ISO-2 list.

    Only for a fact the brief names without its citation; a fact the
    registry does not hold is a gap, never a bullet. The brief's items are
    the rows that bear on the study; its background rows are not cited.
    """
    if ctx.deps.turn.model is None:
        return {"error": "No model is configured for this turn."}
    outcome = await run_policy_researcher(
        ctx.deps.turn,
        question=question,
        countries=countries,
        technologies=technologies,
        topic_id=topic_id,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()


async def run_report_writer(
    deps: TurnDeps,
    *,
    brief: str,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ReportBrief | ReportFailure:
    """Write report.md from the brief, returning what landed or why not."""
    prompt = f"Brief from the consultant:\n{brief.strip()}"
    return await run_nested(
        report_agent,
        prompt,
        deps=deps,
        nested_deps=ReportWriterDeps(turn=deps, brief=brief),
        usage=usage,
        name="report_writer",
        parent_id=parent_id,
        on_failure=lambda message: ReportFailure(error=message),
        request_limit=REPORT_REQUEST_LIMIT,
    )
