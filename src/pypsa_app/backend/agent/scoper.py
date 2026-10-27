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

The model decides, the code copies. Its final answer is a `ScopingDecision`:
the ids of the topic, carriers and methods it read, a sentence per carrier,
the data flags and the plain summary. Every tool records what it returned
on `ScoperDeps`, and `assemble_brief` joins the decision to those records,
so the card text in the brief (approach, trade-offs, limitations, the
methods' what and notes) is the card's own, never retyped by the model. An
id the decision names that no tool returned is a retry naming the known ones.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
retrieval call forwarded to the outer stream tagged "scoper".
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.usage import RunUsage

from agent_contract.knowledge import (
    ALL_SECTORS,
    CarrierBook,
    Countries,
    Model,
    Sectors,
    TopicQuestion,
)
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import (
    family_grades,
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
    # The topic's own interview cards, carried as written: the consultant asks
    # each with `ask_user` in the batch after the topic card settles.
    questions: list[TopicQuestion] = Field(default_factory=list)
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
    # The scoper's one sentence on why this carrier bears on the question.
    why: str = ""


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


class CarrierPick(BaseModel):
    """One carrier card the scoper opened and keeps in the brief."""

    id: str = Field(description="The card's id, as get_carrier returned it.")
    book: CarrierBook | None = Field(
        default=None, description="The card's book; only needed when an id is in both."
    )
    why: str = Field(
        default="",
        description="One sentence on why this carrier bears on the question.",
    )


class ScopingDecision(BaseModel):
    """The scoper's judgements; the brief is assembled from them and the cards read.

    Every id names a card a tool of this run returned. The card's text is
    copied into the brief by the code, so none of it is repeated here.
    """

    topic_id: str = Field(description="The id of the topic card opened for the study.")
    carriers: list[CarrierPick] = Field(
        default_factory=list,
        description="The carrier cards opened with get_carrier, one entry each.",
    )
    carriers_needed: bool = Field(
        default=False,
        description="True when neither the dispatch nor the question named a carrier.",
    )
    carrier_options: list[str] = Field(
        default_factory=list,
        description=(
            "Up to five list_carriers titles that fit the topic, when carriers_needed."
        ),
    )
    method_ids: list[str] = Field(
        default_factory=list,
        description="The ids of the methods get_methods returned for the card.",
    )
    flags: list[str] = Field(
        default_factory=list,
        description=(
            "Absent (D) datasets the answer rests on, one sentence each; usually empty."
        ),
    )
    plain_summary: str = Field(
        description=(
            "Two to four sentences for a lay reader on how the model treats "
            "the question."
        )
    )
    alternatives: list[str] = Field(
        default_factory=list, description="The other topic ids considered."
    )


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
    # What the tools returned, keyed by id where the decision names one: the
    # brief is assembled from these, never from the model's retelling.
    quality: dict[str, Any] | None = None
    topic_cards: dict[str, dict[str, Any]] = field(default_factory=dict)
    carrier_cards: list[dict[str, Any]] = field(default_factory=list)
    method_cards: dict[str, dict[str, Any]] = field(default_factory=dict)


scoper_agent: Agent[ScoperDeps, ScopingDecision | ScopingFailure] = Agent(
    deps_type=ScoperDeps,
    output_type=(ScopingDecision, ScopingFailure),
    instructions=SCOPER_INSTRUCTIONS,
    # A decision naming an unopened card is cheap to fix: give the topic, a
    # carrier and a method one retry each inside the run's request budget.
    retries=3,
)


@effects.tool(scoper_agent, touches=frozenset())
async def get_data_quality(ctx: RunContext[ScoperDeps]) -> dict[str, Any]:
    """Fetch the data quality of the countries the dispatch names, by data family.

    A few countries come back one card each; many (or all) as a per-family
    roll-up with the worst grade and the countries at each grade. Call it
    first; the brief carries every family's worst grade from it, and its
    absent datasets are what the flags name.
    """
    quality = await study_data_quality_impl(
        ctx.deps.turn, ctx.deps.model, ctx.deps.countries
    )
    ctx.deps.quality = quality
    return quality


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
    names. The brief carries the card's text as written; the decision names
    the card by id.

    Args:
        topic_id: The topic's id from list_topics, or the dispatch's Topic: line.
    """
    card = await get_topic_card_impl(ctx.deps.turn, ctx.deps.model, topic_id)
    ctx.deps.card_methods = [
        str(row["id"])
        for row in card.get("methods") or []
        if isinstance(row, dict) and row.get("id")
    ]
    ctx.deps.topic_cards[str(card["id"])] = card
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
    result names the book the card lives in. The brief carries the card's
    title, summary and rungs from here; the decision names it by id.

    Args:
        carrier_id: The card's id from list_carriers or the dispatch.
        book: Optional; narrows the lookup when known, else both books are searched.
    """
    card = await get_carrier_impl(ctx.deps.turn, ctx.deps.model, carrier_id, book)
    if _find_carrier(ctx.deps.carrier_cards, str(card["id"]), card["book"]) is None:
        ctx.deps.carrier_cards.append(card)
    return card


@effects.tool(scoper_agent, touches=frozenset(), retries=2)
async def get_methods(
    ctx: RunContext[ScoperDeps], method_ids: list[str]
) -> list[dict[str, Any]]:
    """Fetch the methods the topic card names, reduced to the study's model,
    in one call. The brief carries each method's what and notes from here;
    the decision names them by id.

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
    cards = [
        await get_method_impl(ctx.deps.turn, ctx.deps.model, method_id)
        for method_id in method_ids
    ]
    for card in cards:
        ctx.deps.method_cards[str(card["id"])] = card
    return cards


@scoper_agent.output_validator
async def check_decision(
    ctx: RunContext[ScoperDeps], output: ScopingDecision | ScopingFailure
) -> ScopingDecision | ScopingFailure:
    """A decision naming a card no tool returned goes back as a retry."""
    if isinstance(output, ScopingDecision):
        assemble_brief(ctx.deps, output)
    return output


def _find_carrier(
    cards: list[dict[str, Any]], carrier_id: str, book: CarrierBook | None
) -> dict[str, Any] | None:
    for card in cards:
        if card["id"] == carrier_id and (book is None or card["book"] == book):
            return card
    return None


def _known(ids: list[str]) -> str:
    return ", ".join(ids) if ids else "none"


def _topic_verdict(deps: ScoperDeps, topic_id: str) -> TopicVerdict:
    card = deps.topic_cards.get(topic_id)
    if card is None:
        known = _known(list(deps.topic_cards))
        msg = (
            f"No topic card {topic_id!r} was opened in this run (opened: {known}); "
            "open the chosen topic with get_topic_card and name its id."
        )
        raise ModelRetry(msg)
    anchor = card.get("version_anchor") or {}
    return TopicVerdict(
        id=str(card["id"]),
        title=str(card.get("title", "")),
        approach=str(card.get("approach", "")),
        trade_offs=[str(t) for t in card.get("trade_offs") or []],
        limitations=[str(t) for t in card.get("limitations") or []],
        questions=[
            TopicQuestion.model_validate(q) for q in card.get("questions") or []
        ],
        version_anchor=str(anchor.get("ref", "")) if isinstance(anchor, dict) else "",
    )


def _carrier_note(deps: ScoperDeps, pick: CarrierPick) -> CarrierNote:
    card = _find_carrier(deps.carrier_cards, pick.id, pick.book)
    if card is None:
        known = _known([c["id"] for c in deps.carrier_cards])
        msg = (
            f"No carrier card {pick.id!r} was opened in this run (opened: {known}); "
            "open it with get_carrier first, or leave it out."
        )
        raise ModelRetry(msg)
    section = card.get("section") or {}
    rungs: list[str] = []
    for row in section.get("boundary") or []:
        rung = str(row.get("rung", "")) if isinstance(row, dict) else ""
        if rung and rung not in rungs:
            rungs.append(rung)
    return CarrierNote(
        book=card["book"],
        id=str(card["id"]),
        title=str(card.get("title", "")),
        summary=str(card.get("summary", "")),
        rungs=rungs,
        executable=bool(rungs),
        why=pick.why,
    )


def _method_note(deps: ScoperDeps, method_id: str) -> MethodNote:
    card = deps.method_cards.get(method_id)
    if card is None:
        known = _known(list(deps.method_cards))
        msg = (
            f"No method {method_id!r} was fetched in this run (fetched: {known}); "
            "fetch it with get_methods first, or leave it out."
        )
        raise ModelRetry(msg)
    return MethodNote(
        id=str(card["id"]),
        family=str(card.get("family", "")),
        what=str(card.get("what", "")),
        notes=str(card.get("notes", "")),
    )


def assemble_brief(deps: ScoperDeps, decision: ScopingDecision) -> ScopingBrief:
    """The brief: the decision's judgements joined to the cards the tools returned.

    Raises `ModelRetry` naming the known ids when the decision names a topic,
    carrier or method no tool of this run returned.
    """
    topic = _topic_verdict(deps, decision.topic_id)
    carriers: list[CarrierNote] = []
    for pick in decision.carriers:
        note = _carrier_note(deps, pick)
        if all((c.book, c.id) != (note.book, note.id) for c in carriers):
            carriers.append(note)
    methods = [
        _method_note(deps, method_id)
        for method_id in dict.fromkeys(decision.method_ids)
    ]
    return ScopingBrief(
        model=deps.model,
        countries=deps.countries,
        data_quality=DataQuality(
            families=family_grades(deps.quality) if deps.quality else {},
            flags=decision.flags,
        ),
        topic=topic,
        carriers=carriers,
        carriers_needed=decision.carriers_needed,
        carrier_options=decision.carrier_options,
        methods=methods,
        plain_summary=decision.plain_summary,
        alternatives=decision.alternatives,
    )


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
    outcome = await run_nested(
        scoper_agent,
        _dispatch_prompt(scoper_deps),
        deps=deps,
        nested_deps=scoper_deps,
        usage=usage,
        name="scoper",
        parent_id=parent_id,
        on_failure=lambda message: ScopingFailure(error=message),
        # Data quality, the topic list, the card, the carrier list, up to three
        # cards, the methods in one call, the decision, plus a retry or two:
        # more calls than the default budget.
        request_limit=TREE.nested("scoper").request_limit,
    )
    if isinstance(outcome, ScopingDecision):
        # The validator already joined it once; a second join cannot retry.
        return assemble_brief(scoper_deps, outcome)
    return outcome
