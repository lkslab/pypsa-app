"""The policy researcher: a nested agent that reads the policy registry.

The consultant never queries a registry table itself. It hands the question,
the country and the technologies at stake to the researcher, which checks
coverage, queries only the tables worth querying, and returns the rows that
bear on the question as typed items: each carries the name and source URL a
Policy Context bullet shows and the table and record id its refs comment
tracks, so a bullet is written from an item and never from memory.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
registry call forwarded to the outer stream tagged "policy_researcher".
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.policy_tools import get_policy_coverage_impl, query_policy_impl
from agent.registry import Table
from agent.subagent import run_nested

POLICY_INSTRUCTIONS = """\
You research the policy registry for one question and return a typed
brief. You never talk to the user and never write artifacts; the consultant
brings your items to the user.

Coverage first: call get_policy_coverage and read its note. Query a table
with query_policy only where its verdict is complete or partial, one table
per call, narrowed by the technologies and years the question names. A
seed table is thin: say so in gaps. A missing table means nothing was
collected, never that the country has no policy: say that in gaps too.

Keep only the rows that bear on the question, at most eight, each as an
item copied from a returned row: its table and record_id, the instrument
or source name, its source_url, its year and technology when the row has
them, a one-sentence plain summary, and why it matters here. Never invent
a row or a URL. plain_summary is two to five sentences for a lay reader,
naming no ids or file names. If the registry holds nothing usable for the
country, return PolicyFailure saying so.
"""

# Enough for coverage, one query per table and the brief.
POLICY_REQUEST_LIMIT = 8


class PolicyItem(BaseModel):
    """One registry row the study should cite, as a bullet needs it."""

    table: Table
    record_id: str
    name: str
    summary: str
    source_url: str
    year: str = ""
    technology: str = ""
    relevance: str = ""


class PolicyBrief(BaseModel):
    """What the registry says bears on one question, for the consultant."""

    country: str
    coverage: dict[str, str] = Field(default_factory=dict)
    items: list[PolicyItem] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class PolicyFailure(BaseModel):
    """The registry holds nothing usable, or could not be read."""

    error: str


@dataclass
class PolicyDeps:
    turn: TurnDeps
    question: str
    country: str
    technologies: list[str] = field(default_factory=list)
    topic_id: str | None = None


policy_agent: Agent[PolicyDeps, PolicyBrief | PolicyFailure] = Agent(
    deps_type=PolicyDeps,
    output_type=(PolicyBrief, PolicyFailure),
    instructions=POLICY_INSTRUCTIONS,
)


@policy_agent.tool
async def get_policy_coverage(
    ctx: RunContext[PolicyDeps], country: str
) -> dict[str, Any]:
    """Check the registry's per-table coverage for a country. Call it first."""
    return await get_policy_coverage_impl(ctx.deps.turn, country)


@policy_agent.tool
async def query_policy(
    ctx: RunContext[PolicyDeps],
    country: str,
    table: Table,
    year: int | None = None,
    technology: str | None = None,
    scenario: str | None = None,
) -> dict[str, Any]:
    """Fetch one policy table's rows for a country, one table per call.

    Narrow by year, technology or scenario; an unresolved technology token
    retries with the taxonomy names it accepts.
    """
    return await query_policy_impl(
        ctx.deps.turn,
        country,
        table,
        year=year,
        technology=technology,
        scenario=scenario,
    )


def _dispatch_prompt(deps: PolicyDeps) -> str:
    lines = [f"Question: {deps.question}", f"Country: {deps.country}"]
    if deps.technologies:
        lines.append(f"Technologies: {', '.join(deps.technologies)}")
    if deps.topic_id:
        lines.append(f"Topic: {deps.topic_id}")
    return "\n".join(lines)


async def run_policy_researcher(
    deps: TurnDeps,
    *,
    question: str,
    country: str,
    technologies: list[str] | None = None,
    topic_id: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> PolicyBrief | PolicyFailure:
    """Research one question's policy context, returning the brief or why not."""
    policy_deps = PolicyDeps(
        turn=deps,
        question=question,
        country=country.strip().upper(),
        technologies=list(technologies or []),
        topic_id=topic_id,
    )
    return await run_nested(
        policy_agent,
        _dispatch_prompt(policy_deps),
        deps=deps,
        nested_deps=policy_deps,
        usage=usage,
        name="policy_researcher",
        parent_id=parent_id,
        on_failure=lambda message: PolicyFailure(error=message),
        request_limit=POLICY_REQUEST_LIMIT,
    )
