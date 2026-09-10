"""The scoper: a nested agent that reads the knowledge base for one question.

The consultant never opens a card itself. It hands the user's question and
country to the scoper, which works the retrieval discipline (data quality
first, one topic card, only the recipes and methods that card names) and
returns a typed brief: the grades, the coverage verdict, what the cards
name, whether a study can be scoped, and a plain summary the consultant
relays. The rules that keep model claims tied to cards live here, in the
one place that reads cards, and the brief's fields are the citations.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
retrieval call forwarded to the outer stream tagged "scoper".
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.knowledge import Model, RecipeBook
from agent.knowledge_tools import (
    get_data_quality_impl,
    get_method_impl,
    get_recipe_impl,
    get_topic_card_impl,
    list_topics_impl,
)
from agent.subagent import run_nested

SCOPER_INSTRUCTIONS = """\
You scope one energy question against the knowledge base and return a
typed brief. You never talk to the user and never write artifacts; the
consultant relays your brief in plain language.

Honesty before promises: the country's data-quality grades and the topic
card's coverage verdict come before any wiring. Retrieval discipline:
1. Call get_data_quality first. Put every dataset graded C, D, fair or poor
   into flags, in plain words: those mean silent proxy fallbacks.
2. Call list_topics, pick the one topic whose question and when_to_use
   match the question, and open it with get_topic_card. Read coverage,
   approach and pitfalls before anything else: approach is how the model
   treats the question, pitfalls are the caveats to carry into the brief
   verbatim. A coverage of gap cannot scope a study: set can_scope false
   and say why in plain_summary. Name the other
   topics you considered in alternatives.
3. Open at most three of the recipes the card names, through get_recipe,
   the ones that bear on the question. A recipe's boundary ladder gives
   its rungs; only L0 and L1 execute in this deployment, so a recipe is
   executable when its ladder holds one of those. No executable recipe
   also means can_scope false.
4. Fetch a method with get_method only when the card names it for this
   model. A method exists only once get_method returned it.
5. Never open a card the topic does not name, never carry a section over
   from another model, and never state a mechanism the cards do not. If no
   topic fits, return ScopingFailure naming the nearest topic.

policy_relevant is true when the question is policy-shaped (targets,
mandates, subsidies, phase-outs) or the topic's defaults hinge on a policy
instrument, never for "how do I model X". plain_summary is three to six
sentences for a lay reader: what the model can and cannot say about the
question, the coverage verdict in words, and the data caveats, with no
ids or file names in it.
"""

Coverage = Literal["ready", "partial", "gap", "unknown"]


class DataQuality(BaseModel):
    """A country's grades as get_data_quality returned them, with the caveats."""

    overall: str
    scorecard: dict[str, str] = Field(default_factory=dict)
    # Plain-language warnings for every weak grade, empty when there is none.
    flags: list[str] = Field(default_factory=list)


class TopicVerdict(BaseModel):
    """The one topic card the study would run on, and what it says it covers."""

    id: str
    title: str
    coverage: Coverage
    # How the model treats the question, as the card states it.
    approach: str = ""
    # The card's caveats, carried as written so the consultant can relay them.
    pitfalls: list[str] = Field(default_factory=list)
    # The card's version anchor ref for this model, the citation's version.
    version_anchor: str = ""


class RecipeNote(BaseModel):
    """One recipe the card names, with the rungs its boundary ladder offers."""

    book: RecipeBook
    id: str
    summary: str = ""
    rungs: list[str] = Field(default_factory=list)
    # True when the ladder holds L0 or L1, the rungs this deployment executes.
    executable: bool = False


class MethodNote(BaseModel):
    """One method the card names, as get_method returned it."""

    id: str
    family: str = ""
    what: str = ""


class ScopingBrief(BaseModel):
    """What the knowledge base says about one question, for the consultant."""

    model: Model
    country: str
    data_quality: DataQuality
    topic: TopicVerdict
    recipes: list[RecipeNote] = Field(default_factory=list)
    methods: list[MethodNote] = Field(default_factory=list)
    policy_relevant: bool = False
    policy_why: str = ""
    # False when the coverage is gap or no named recipe executes here.
    can_scope: bool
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
    country: str
    model: Model


scoper_agent: Agent[ScoperDeps, ScopingBrief | ScopingFailure] = Agent(
    deps_type=ScoperDeps,
    output_type=(ScopingBrief, ScopingFailure),
    instructions=SCOPER_INSTRUCTIONS,
)


@scoper_agent.tool
async def get_data_quality(ctx: RunContext[ScoperDeps], country: str) -> dict[str, Any]:
    """Fetch the country's data-quality scorecard by two-letter ISO code (e.g. DE).

    Call it first, and carry its weak grades into the brief's flags.
    """
    return await get_data_quality_impl(ctx.deps.turn, ctx.deps.model, country)


@scoper_agent.tool
async def list_topics(ctx: RunContext[ScoperDeps]) -> list[dict[str, Any]]:
    """List the knowledge-base topics that have a section for the study's model.

    Each row carries the topic's coverage, so what is wired up shows before
    a card is opened. A topic absent from the list is not covered.
    """
    return await list_topics_impl(ctx.deps.turn, ctx.deps.model)


@scoper_agent.tool
async def get_topic_card(ctx: RunContext[ScoperDeps], topic_id: str) -> dict[str, Any]:
    """Open one topic card as it applies to the study's model: coverage,
    approach and pitfalls first, then the recipes, methods, defaults and
    plots it names.

    Args:
        topic_id: The topic's id from list_topics.
    """
    return await get_topic_card_impl(ctx.deps.turn, ctx.deps.model, topic_id)


@scoper_agent.tool
async def get_recipe(
    ctx: RunContext[ScoperDeps], book: RecipeBook, recipe_id: str
) -> dict[str, Any]:
    """Fetch one recipe the topic card names, reduced to the study's model.

    Its section's boundary ladder lists the rungs a change can take.

    Args:
        book: The recipe book the topic card names it under.
        recipe_id: The recipe's id from the topic card.
    """
    return await get_recipe_impl(ctx.deps.turn, ctx.deps.model, book, recipe_id)


@scoper_agent.tool
async def get_method(ctx: RunContext[ScoperDeps], method_id: str) -> dict[str, Any]:
    """Fetch one method the topic card names, reduced to the study's model.

    Args:
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps.turn, ctx.deps.model, method_id)


def _dispatch_prompt(question: str, country: str, model: Model) -> str:
    return "\n".join(
        [
            f"Question: {question}",
            f"Country: {country}",
            f"Model: {model}",
        ]
    )


async def run_scoper(
    deps: TurnDeps,
    *,
    question: str,
    country: str,
    model: Model,
    usage: RunUsage,
    parent_id: str | None = None,
) -> ScopingBrief | ScopingFailure:
    """Scope one question, returning the brief or why none could be made."""
    scoper_deps = ScoperDeps(
        turn=deps, question=question, country=country.strip().upper(), model=model
    )
    return await run_nested(
        scoper_agent,
        _dispatch_prompt(question, scoper_deps.country, model),
        deps=deps,
        nested_deps=scoper_deps,
        usage=usage,
        name="scoper",
        parent_id=parent_id,
        on_failure=lambda message: ScopingFailure(error=message),
    )
