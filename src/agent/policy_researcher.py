"""The policy researcher: a nested agent that reads the policy registry.

The consultant never queries a registry table itself. It hands the question,
the countries the study covers and the technologies at stake to the
researcher. The dispatch
reads the registry once before the model runs (`policy_tools.prefetch_policy`)
and the session's tracker.yaml, and the researcher's job is judgement: which
of those rows would change a number or a setting in the study as framed,
returned as typed items, each carrying the name and source URL a Policy
Context bullet shows and the table and record id its refs comment tracks, so
a bullet is written from an item and never from memory. Everything else it
found goes into a background list the consultant keeps for a follow-up.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
registry call forwarded to the outer stream tagged "policy_researcher".
"""

import logging
from dataclasses import dataclass, field
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import read_artifact_impl
from agent.deps import TurnDeps
from agent.knowledge import Countries, Model
from agent.knowledge_tools import DEFAULT_MODEL, normalize_countries, render_countries
from agent.policy_tools import (
    PolicyPrefetch,
    prefetch_policy,
    query_policy_impl,
    render_prefetch,
)
from agent.registry import RegistryError, Table
from agent.subagent import run_nested

log = logging.getLogger(__name__)

POLICY_INSTRUCTIONS = """\
You judge which policy registry rows bear on one study and return a typed
brief. You never talk to the user and never write artifacts; the consultant
brings your items to the user.

The prompt already holds the registry's coverage for the study's countries
and the rows of the tables worth reading, narrowed to the technologies at
stake, plus the study framing settled so far. Work from those rows. Call
query_policy only for what they do not show and the question needs: another
technology the coverage lines list as present, a scenario, or the assets
table when the question is about the existing fleet. Never re-query what
the prompt shows. A study of every country the model covers comes with the
bloc-level rows and a count of how many countries have national rows: judge
the bloc rows, and query one country only when the question names it.

A row is directly relevant only when it would change a number or a setting
in the study as framed: a binding target for a study carrier at or before a
planning horizon, a phase-out or ban that removes a carrier the study
includes, a subsidy that changes the cost of a study carrier, or the
economy-wide target when emissions_target is unsettled or the question is
about it. The instrument the study framing's policy key names is an item
whenever the registry holds a row for it. When legislated and announced rows
cover the same target, keep the legislated one. Everything else you saw
(adjacent technologies, expired instruments, targets past the horizon,
assets, thin seed rows) is background, not an item.

items: at most five, each copied from a row: its table and record_id, the
instrument or source name, its source_url, its year and technology when the
row has them, a one-sentence summary, and relevance naming the framing it
binds (the horizon year, the carrier, the emissions target). background: at
most eight, one line each saying what the row is and why it is not
load-bearing here. Never invent a row or a URL. A seed table is thin: say
so in gaps. A missing table means nothing was collected, never that the
country has no policy: say that in gaps too. plain_summary is two to five
sentences for a lay reader about the items only, naming no ids or file
names, closing with one clause that background rows exist when they do. If
the registry holds nothing usable for the country, return PolicyFailure
saying so.
"""

# The brief in one request in the common case, with room for a follow-up
# query or two.
POLICY_REQUEST_LIMIT = 4

_TRACKER_HEADING = "Study framing (tracker.yaml):"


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
    # The settled tracker keys rendered for the prompt; None without a
    # project (a chat session) or when the back-channel read failed.
    tracker: str | None = None


policy_agent: Agent[PolicyDeps, PolicyBrief | PolicyFailure] = Agent(
    deps_type=PolicyDeps,
    output_type=(PolicyBrief, PolicyFailure),
    instructions=POLICY_INSTRUCTIONS,
)


@policy_agent.tool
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


def render_tracker(text: str) -> str:
    """The settled tracker keys as `key: value (why)` lines for the prompt."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return "tracker.yaml could not be parsed"
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, dict) or not keys:
        return "no keys settled yet"
    lines = []
    for key, entry in keys.items():
        if isinstance(entry, dict):
            value, why = entry.get("value"), entry.get("why", "")
        else:
            value, why = entry, ""
        line = f"{key}: {value}"
        if why:
            line += f" ({why})"
        lines.append(line)
    return "\n".join(lines)


async def _read_tracker(deps: TurnDeps) -> str | None:
    """The tracker rendered for the prompt, or None when there is none."""
    if deps.project is None:
        return None
    try:
        text = await read_artifact_impl(deps, "tracker.yaml")
    except ModelRetry as e:
        log.warning(
            "policy researcher could not read tracker.yaml: %s",
            e,
            extra={"project_id": deps.project.project_id},
        )
        return None
    return render_tracker(text)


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
    lines.append(_TRACKER_HEADING)
    lines.append(
        deps.tracker
        if deps.tracker is not None
        else "no tracker (no project in this session); judge against the question"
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
        tracker=await _read_tracker(deps),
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
