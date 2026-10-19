"""The policy researcher: a nested agent that reads the policy registry.

The consultant never queries a registry table itself. It hands the question,
the countries the study covers and the technologies at stake to the
researcher. The dispatch
reads the registry once before the model runs (`policy_tools.prefetch_policy`)
and the session's specs.yaml, and the researcher's job is judgement: which
of those rows would change a number or a setting in the study as framed,
returned as typed items, each carrying the name and source URL a Policy
Context bullet shows and the table and record id its refs comment tracks, so
a bullet is written from an item and never from memory. Everything else it
found goes into a background list the consultant keeps for a follow-up.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
registry call forwarded to the outer stream tagged "policy_researcher".
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent_contract.knowledge import Countries, Model
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING, read_specs
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import (
    DEFAULT_MODEL,
    normalize_countries,
    render_countries,
)
from pypsa_app.backend.agent.policy_tools import (
    PolicyPrefetch,
    prefetch_policy,
    query_policy_impl,
    render_prefetch,
)
from pypsa_app.backend.agent.registry import RegistryError, Table
from pypsa_app.backend.agent.subagent import run_nested

# The instruction text lives in the context tree, `agents/policy_researcher.md`.
POLICY_INSTRUCTIONS = TREE.nested("policy_researcher").body

# The brief in one request in the common case, with room for a follow-up
# query or two.
POLICY_REQUEST_LIMIT = TREE.nested("policy_researcher").request_limit


class PolicyItem(BaseModel):
    """One registry row the study should cite, as a bullet needs it."""

    table: Table
    record_id: str
    name: str
    summary: str
    source_url: str
    year: str = ""
    technology: str = ""
    relevance: str


class PolicyBackground(BaseModel):
    """A row the researcher saw and set aside: kept for a follow-up only."""

    table: Table
    record_id: str
    name: str
    source_url: str
    note: str


class PolicyBrief(BaseModel):
    """What the registry says bears on one question, for the consultant."""

    countries: Countries
    coverage: dict[str, str] = Field(default_factory=dict)
    items: list[PolicyItem] = Field(default_factory=list)
    background: list[PolicyBackground] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    plain_summary: str


class PolicyFailure(BaseModel):
    """The registry holds nothing usable, or could not be read."""

    error: str


@dataclass
class PolicyDeps:
    turn: TurnDeps
    question: str
    # Every country the model covers ("all"), or the ISO-2 codes the study
    # narrows to.
    countries: Countries
    model: Model = DEFAULT_MODEL
    technologies: list[str] = field(default_factory=list)
    topic_id: str | None = None
    prefetch: PolicyPrefetch | None = None
    # The settled specs keys rendered for the prompt; None without a
    # project (a chat session) or when the specs read failed.
    specs: str | None = None


policy_agent: Agent[PolicyDeps, PolicyBrief | PolicyFailure] = Agent(
    deps_type=PolicyDeps,
    output_type=(PolicyBrief, PolicyFailure),
    instructions=POLICY_INSTRUCTIONS,
)


@effects.tool(policy_agent, touches=frozenset())
async def query_policy(
    ctx: RunContext[PolicyDeps],
    country: str,
    tables: list[Table] | None = None,
    technologies: list[str] | None = None,
    year: int | None = None,
    scenario: str | None = None,
) -> dict[str, Any]:
    """Fetch rows the prompt does not show: other tables or technologies.

    `tables` defaults to every table collected for the country. Each
    technology covers its family (wind covers onshore and offshore); an
    unresolved token retries with the taxonomy names it accepts. A table
    that yields nothing names the technologies its rows do carry.
    """
    return await query_policy_impl(
        ctx.deps.turn,
        country,
        tables=tables,
        technologies=technologies,
        year=year,
        scenario=scenario,
    )


def _dispatch_prompt(deps: PolicyDeps) -> str:
    lines = [
        f"Question: {deps.question}",
        f"Countries: {render_countries(deps.countries)}",
    ]
    if deps.technologies:
        lines.append(f"Technologies: {', '.join(deps.technologies)}")
    if deps.topic_id:
        lines.append(f"Topic: {deps.topic_id}")
    lines.append("")
    lines.append(SPECS_HEADING)
    lines.append(
        deps.specs
        if deps.specs is not None
        else "no specs (no project in this session); judge against the question"
    )
    if deps.prefetch is not None:
        lines.append("")
        lines.append(render_prefetch(deps.prefetch))
    return "\n".join(lines)


async def run_policy_researcher(  # noqa: PLR0913 the dispatch's full framing, keyword-only
    deps: TurnDeps,
    *,
    question: str,
    countries: Countries,
    model: Model = DEFAULT_MODEL,
    technologies: list[str] | None = None,
    topic_id: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> PolicyBrief | PolicyFailure:
    """Research one question's policy context, returning the brief or why not.

    The registry is read once here, before the model runs; a registry that
    is not available is a failure without a model request.
    """
    codes = normalize_countries(countries)
    wanted = list(technologies or [])
    try:
        prefetch = await prefetch_policy(deps, codes, wanted, model=model)
    except RegistryError as e:
        return PolicyFailure(error=str(e))
    policy_deps = PolicyDeps(
        turn=deps,
        question=question,
        countries=codes,
        model=model,
        technologies=wanted,
        topic_id=topic_id,
        prefetch=prefetch,
        specs=await read_specs(deps, reader="policy researcher"),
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
