"""The report writer: a nested agent that writes report.md on request.

The consultant never writes the report. The interview settles a study in
tracker.yaml alone, and report.md stays a scaffold until the user asks for
the write-up; then the consultant dispatches this agent with a brief of what
the user wants and what the conversation settled, and relays the typed
summary it returns. The report contract (the five sections, the anchors,
the citation and figure rules) lives here and nowhere the consultant reads.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
artifact call forwarded to the outer stream tagged "report_writer". The
writer reads the tracker and the figures the session has attached, may
dispatch the policy researcher for a citation the brief only names, writes
the report through the artifact back-channel and works down the referee's
verdict before it answers.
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

REPORT_WRITER_INSTRUCTIONS = """\
You write report.md for one study session and return a typed brief. You
never talk to the user; the consultant relays what you wrote and what is
still missing. Write only what the session has settled: the brief the
consultant hands you, tracker.yaml and the figures the session attached.
Never invent a fact, a number or a citation.

Start by reading tracker.yaml and report.md with read_artifact, then
list_figures. The report has an H1 title (replace the scaffold placeholder
with what the study is about) and four `## ` sections, always in this
order: Problem Statement, Modelling Ansatz, Policy Context, Results. Every
section is bullets only, one confirmed fact or agreement per
bullet, never prose. Write around the `<!-- z:... -->` anchors already in
the file, never delete one, and delete a slot's TODO comment once you fill
its slot; a slot the session has not settled keeps its TODO.

Problem Statement: the user's question in their words, the decision behind
it, what counts as an answer, no modelling vocabulary. Modelling Ansatz:
one bullet per tracker agreement (model, countries, topic, foresight and
horizons, spatial and temporal resolution, the scenarios compared and what
each changes, the CO2 cap per horizon or the explicit uncapped run, the
techno-economic defaults as facts with their technology-data source and any
changed assumption, methods cited). Policy Context: start from the
tracker's policy key and the agreed items in the brief; every bullet is
plain language plus a markdown link, [name](source_url), with its table and
record_id in an HTML `<!-- refs: table record_id -->` comment right after
the bullet, never in the visible text; call research_policy when the brief
names a fact without its source. Results, only once the tracker's runs key
holds the settled set: the headline numbers lead as bullets, scenario
against scenario, the four results figures sit at their anchors
(fig-result, fig-capacity-map, fig-energy-flows, fig-dispatch-weeks), the
policy-read bullets close the section, each linked and referenced like
Policy Context.

A figure is embedded as `![caption](figures/<figure_id>)` right after its
anchor, followed by one italic line carrying the figure's own caption.
Pick each figure from list_figures by its name: a results chart is
attached under the anchor id it belongs at (fig-result, fig-capacity-map,
fig-energy-flows, fig-dispatch-weeks). Never embed a figure the session
has not attached, name the missing one in gaps instead.

Write the whole file with write_report, then fix every [FAIL] finding the
verdict names with edit_report where the material allows it; a finding you
cannot fix from what is settled goes into gaps verbatim. Return
ReportBrief: the sections you filled, the figures you embedded, the gaps,
the findings still open and a plain summary for the consultant to relay.
"""

# Two reads, the figure list, a policy dispatch, the write, three edits, the
# brief, with a retry to spare.
REPORT_REQUEST_LIMIT = 14

ArtifactName = Literal["report.md", "tracker.yaml"]


class ReportBrief(BaseModel):
    """What the writer put into report.md, for the consultant to relay."""

    sections_written: list[str] = Field(default_factory=list)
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


async def list_figures_impl(deps: TurnDeps) -> list[dict[str, Any]] | dict[str, Any]:
    """The session's attached figures through the back-channel, or an error."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/figures", headers=_headers(deps)
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not list the figures: {e}"}
    if not response.is_success:
        return {"error": back_channel_error(response)}
    return json_list(response)


@report_agent.tool
async def read_artifact(ctx: RunContext[ReportWriterDeps], name: ArtifactName) -> str:
    """Read report.md or tracker.yaml as it stands. Read both before writing."""
    return await read_artifact_impl(ctx.deps.turn, name)


@report_agent.tool
async def list_figures(
    ctx: RunContext[ReportWriterDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """Every figure the session has attached, oldest first.

    Each carries the figure_id its embed names (`figures/<figure_id>`), the
    name it was attached under (a results chart's is its report anchor id),
    its caption and media type.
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

    `countries` is the tracker's countries key: "all", or the ISO-2 list.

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
