"""The scoper: a nested agent that reads the knowledge base for one question.

The consultant never opens a card itself. It hands the user's question and
the countries the study covers to the scoper, which works the retrieval
discipline (data quality first, one topic card, the carrier cards the
question names, only the methods that card names, read in one call) and
returns a typed brief: the grades, what the
cards name, the limitations they carry, and a plain summary the consultant
relays. Every topic can be modelled; the brief says how and what to design
around. The rules that keep model claims tied to cards live here, in the
one place that reads cards, and the brief's fields are the citations.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
retrieval call forwarded to the outer stream tagged "scoper".
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import RunUsage

from agent_contract.knowledge import ALL_SECTORS, CarrierBook, Countries, Model, Sectors
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import (
    get_carrier_impl,
    get_method_impl,
    get_topic_card_impl,
    list_carriers_impl,
    list_topics_impl,
    normalize_countries,
    render_countries,
    study_data_quality_impl,
)
from pypsa_app.backend.agent.subagent import run_nested

# The instruction text lives in the context tree, `agents/scoper.md`.
SCOPER_INSTRUCTIONS = TREE.nested("scoper").body


class DataQuality(BaseModel):
    """The studied countries' grades per data family, and the gaps that matter."""

    # Worst grade (A to D) per data family across the study's countries, kept
    # whole so the consultant can answer a data question later.
    families: dict[str, str] = Field(default_factory=dict)
    # The gaps that matter: an absent (D) dataset the answer rests on, one
    # sentence each naming the dataset, what disappears and the countries.
    # Usually empty; a borrowed number (C) is never a flag, and a family's D
    # from a dataset the question does not use is none either.
    flags: list[str] = Field(default_factory=list)


class TopicVerdict(BaseModel):
    """The one topic card the study would run on, and what it says it covers."""

    id: str
    title: str
    # How the model treats the question, as the card states it.
    approach: str = ""
    # Where a study spends its resolution, compute and scenarios and what it
    # can then say, carried as written: the consultant raises each at the
    # interview question it bears on.
    trade_offs: list[str] = Field(default_factory=list)
    # What the model does not represent or gets wrong out of the box, carried
    # as written: what the consultant states once, at the end of the interview.
    limitations: list[str] = Field(default_factory=list)
    # The card's version anchor ref for this model, the citation's version.
    version_anchor: str = ""


class CarrierNote(BaseModel):
    """One carrier card opened for the question, with the rungs its ladder offers."""

    book: CarrierBook
    id: str
    title: str = ""
    summary: str = ""
    rungs: list[str] = Field(default_factory=list)
    # True when the ladder holds any rung: L0/L1 execute as config, the rest
    # as code, data or rule changes.
    executable: bool = False


class MethodNote(BaseModel):
    """One method the card names, as get_methods returned it."""

    id: str
    family: str = ""
    what: str = ""
    # The card's notes, verbatim: the consultant settles keys against them.
    notes: str = ""


class ScopingBrief(BaseModel):
    """What the knowledge base says about one question, for the consultant."""

    model: Model
    countries: Countries
    data_quality: DataQuality
    topic: TopicVerdict
    carriers: list[CarrierNote] = Field(default_factory=list)
    # True when neither the dispatch nor the question named a carrier, so the
    # consultant settles the specs' carriers key: which one (and dispatches
    # again with it) or none in particular (null, no second dispatch).
    carriers_needed: bool = False
    # Titles from list_carriers that fit the topic, for the consultant to offer
    # when carriers_needed; empty otherwise.
    carrier_options: list[str] = Field(default_factory=list)
    methods: list[MethodNote] = Field(default_factory=list)
    plain_summary: str
    alternatives: list[str] = Field(default_factory=list)


class ScopingFailure(BaseModel):
    """No topic covers the question, or the base could not be read."""

    error: str
    nearest_topic: str | None = None


@dataclass
class ScoperDeps:
    turn: TurnDeps
    question: str
    # Every country the model covers ("all"), or the ISO-2 codes the study
    # narrows to.
    countries: Countries
    model: Model
    # Carrier ids or names the consultant passed on, from the user or the question.
    carriers: list[str] = field(default_factory=list)
    # The sectors the study couples: "all" (the model default), or a list.
    sectors: Sectors = ALL_SECTORS
    # The chosen topic: the landing tile's, a playground hand-off's or an
    # earlier brief's. It replaces list_topics; with follow_up the dispatch
    # also opens only the carriers named and skips the rest of the discipline.
    topic_id: str | None = None
    follow_up: bool = False
    # The method ids the opened card names for this model, filled by
    # get_topic_card; get_methods reads nothing outside them.
    card_methods: list[str] = field(default_factory=list)


scoper_agent: Agent[ScoperDeps, ScopingBrief | ScopingFailure] = Agent(
    deps_type=ScoperDeps,
    output_type=(ScopingBrief, ScopingFailure),
    instructions=SCOPER_INSTRUCTIONS,
)


@effects.tool(scoper_agent, touches=frozenset())
async def get_data_quality(ctx: RunContext[ScoperDeps]) -> dict[str, Any]:
    """Fetch the data quality of the countries the dispatch names, by data family.

    A few countries come back one card each; many (or all) as a per-family
    roll-up with the worst grade and the countries at each grade. Call it
    first, and carry its weak grades into the brief's flags.
    """
    return await study_data_quality_impl(
        ctx.deps.turn, ctx.deps.model, ctx.deps.countries
    )


@effects.tool(scoper_agent, touches=frozenset())
async def list_topics(ctx: RunContext[ScoperDeps]) -> list[dict[str, Any]]:
    """List the knowledge-base topics that have a section for the study's model.

    A topic absent from the list has no section for this model; every listed
    one can be modelled, and its card says how and with what limitations.
    """
    return await list_topics_impl(ctx.deps.turn, ctx.deps.model)


@effects.tool(scoper_agent, touches=frozenset())
async def get_topic_card(ctx: RunContext[ScoperDeps], topic_id: str) -> dict[str, Any]:
    """Open one topic card as it applies to the study's model: approach and
    trade-offs and limitations first, then the methods, defaults and plots it
    names.

    Args:
        topic_id: The topic's id from list_topics, or the dispatch's Topic: line.
    """
    card = await get_topic_card_impl(ctx.deps.turn, ctx.deps.model, topic_id)
    ctx.deps.card_methods = [
        str(row["id"])
        for row in card.get("methods") or []
        if isinstance(row, dict) and row.get("id")
    ]
    return card


@effects.tool(scoper_agent, touches=frozenset())
async def list_carriers(
    ctx: RunContext[ScoperDeps],
) -> dict[CarrierBook, list[dict[str, str]]]:
    """List the carrier cards that have a section for the study's model,
    grouped by book (generation_conversion, demand), id and title only.

    A carrier absent from the list has no card for this model. Open one
    with get_carrier; the summary and ladder live there.
    """
    return await list_carriers_impl(ctx.deps.turn, ctx.deps.model)


@effects.tool(scoper_agent, touches=frozenset())
async def get_carrier(
    ctx: RunContext[ScoperDeps], carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Fetch one carrier card, reduced to the study's model.

    Its section's boundary ladder lists the rungs a change can take; the
    result names the book the card lives in.

    Args:
        carrier_id: The card's id from list_carriers or the dispatch.
        book: Optional; narrows the lookup when known, else both books are searched.
    """
    return await get_carrier_impl(ctx.deps.turn, ctx.deps.model, carrier_id, book)


@effects.tool(scoper_agent, touches=frozenset(), retries=2)
async def get_methods(
    ctx: RunContext[ScoperDeps], method_ids: list[str]
) -> list[dict[str, Any]]:
    """Fetch the methods the topic card names, reduced to the study's model,
    in one call.

    Only ids the opened card names are read; any other is refused, so open
    the card first and pass its methods' ids.

    Args:
        method_ids: The methods' ids from the topic card.
    """
    if not ctx.deps.card_methods:
        msg = "No topic card is open; call get_topic_card before get_methods."
        raise ModelRetry(msg)
    strays = [m for m in method_ids if m not in ctx.deps.card_methods]
    if strays:
        msg = (
            f"The topic card does not name {', '.join(strays)}; "
            f"it names {', '.join(ctx.deps.card_methods)}."
        )
        raise ModelRetry(msg)
    return [
        await get_method_impl(ctx.deps.turn, ctx.deps.model, method_id)
        for method_id in method_ids
    ]


def _dispatch_prompt(deps: ScoperDeps) -> str:
    lines = [
        f"Question: {deps.question}",
        f"Countries: {render_countries(deps.countries)}",
        f"Model: {deps.model}",
    ]
    lines.append(f"Sectors: {render_sectors(deps.sectors)}")
    if deps.carriers:
        lines.append(f"Carriers: {', '.join(deps.carriers)}")
    if deps.topic_id:
        mark = "already scoped" if deps.follow_up else "chosen"
        lines.append(f"Topic: {deps.topic_id} ({mark})")
    return "\n".join(lines)


def render_sectors(sectors: Sectors) -> str:
    """The sectors line of a dispatch prompt."""
    if sectors == ALL_SECTORS:
        return "all (every sector the model couples)"
    return ", ".join(sectors)


def normalize_sectors(sectors: Sectors) -> Sectors:
    """`all`, or the sector names lower-cased; the specs holds the vocabulary."""
    if isinstance(sectors, str):
        return ALL_SECTORS
    names = [name.strip().lower() for name in sectors if name.strip()]
    return names or ALL_SECTORS


async def run_scoper(  # noqa: PLR0913 the dispatch's full framing, keyword-only
    deps: TurnDeps,
    *,
    question: str,
    countries: Countries,
    model: Model,
    carriers: list[str] | None = None,
    sectors: Sectors = ALL_SECTORS,
    topic_id: str | None = None,
    follow_up: bool = False,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ScopingBrief | ScopingFailure:
    """Scope one question, returning the brief or why none could be made.

    `topic_id` is the chosen topic, opened in place of listing topics.
    `follow_up` with it marks a second dispatch: the scoper opens that card
    and the carriers named, nothing else. A follow-up without a topic has
    nothing to follow and runs the whole discipline.
    """
    scoper_deps = ScoperDeps(
        turn=deps,
        question=question,
        countries=normalize_countries(countries),
        model=model,
        carriers=[c.strip() for c in carriers or [] if c.strip()],
        sectors=normalize_sectors(sectors),
        topic_id=(topic_id or "").strip() or None,
        follow_up=follow_up,
    )
    return await run_nested(
        scoper_agent,
        _dispatch_prompt(scoper_deps),
        deps=deps,
        nested_deps=scoper_deps,
        usage=usage,
        name="scoper",
        parent_id=parent_id,
        on_failure=lambda message: ScopingFailure(error=message),
        # Data quality, the topic list, the card, the carrier list, up to three
        # cards, the methods in one call, the brief, plus a retry or two:
        # more calls than the default budget.
        request_limit=TREE.nested("scoper").request_limit,
    )
