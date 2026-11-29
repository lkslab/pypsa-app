"""Retrieval tools over the assistant's knowledge base, one card per call,
and the card index that closes the stable instruction prefix.

Each tool reads the turn's bound `Knowledge` handle, so it returns only the
session model's section of a card, and a topic leads with its limitations.
"""

import logging
import re
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import CARRIER_BOOKS, CarrierBook, Knowledge, KnowledgeError
from pypsa_app.backend.agent import effects, family
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.charts.presets import PRESETS

logger = logging.getLogger(__name__)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="knowledge")

# A sentence ends at . ! or ? followed by a capital, a digit or a bracket, so
# "e.g. the" stays one sentence.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")


def available(deps: TurnDeps) -> bool:
    """The retrieval tools show only when the turn has a knowledge handle."""
    return deps.knowledge is not None


instructions = family.instructions(toolset, available)


def _trigger(text: str, cap: int = 160) -> str:
    """The first sentence of `text`, cut at a word boundary past `cap` characters."""
    sentence = _SENTENCE_END.split(" ".join(text.split()), maxsplit=1)[0]
    if len(sentence) <= cap:
        return sentence
    cut = sentence[: cap - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:.") + "…"


def card_index(knowledge: Knowledge) -> str:
    """One line per topic, carrier and method the handle's model covers.

    Empty when the model covers no card.
    """
    groups = {
        "Topics": [
            f"- {t.id}: {t.title} — {_trigger(t.question)}" for t in knowledge.topics()
        ],
        "Carriers": [
            f"- {c.id} [{c.book}]: {c.title} — {_trigger(c.summary)}"
            for c in knowledge.carriers()
        ],
        "Methods": [
            f"- {m.id}: {m.title}{f' ({m.family})' if m.family else ''}"
            f" — {_trigger(m.what)}"
            for m in knowledge.methods()
        ],
    }
    blocks = [
        "\n".join([f"{name}:", *lines]) for name, lines in groups.items() if lines
    ]
    if not blocks:
        return ""
    return TREE.render(
        "knowledge-index", model=knowledge.model, cards="\n\n".join(blocks)
    )


def index_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """The card index, built once per turn since every model request asks again.

    A card that fails to parse drops the index with a warning; the tools still
    surface the error when the model opens that card.
    """
    deps = ctx.deps
    if not available(deps):
        return None
    if deps.knowledge_index is None:
        try:
            deps.knowledge_index = card_index(_handle(deps))
        except KnowledgeError:
            logger.warning("knowledge card index not built", exc_info=True)
            deps.knowledge_index = ""
    return deps.knowledge_index or None


def _handle(deps: TurnDeps) -> Knowledge:
    """The turn's handle, which the gate guarantees whenever a tool is offered."""
    knowledge = deps.knowledge
    assert knowledge is not None  # noqa: S101 - the toolset hides without a handle
    return knowledge


@effects.tool(toolset, touches=frozenset())
async def list_topics(ctx: RunContext[TurnDeps]) -> list[dict[str, str]]:
    """List the knowledge-base topics that cover this session's model.

    Each row carries the question the topic answers. Start here when scoping
    a study.
    """
    with family.model_facing():
        return [
            {"id": topic.id, "title": topic.title, "question": topic.question}
            for topic in _handle(ctx.deps).topics()
        ]


async def get_topic_card_impl(deps: TurnDeps, topic_id: str) -> dict[str, Any]:
    """The body of `get_topic_card`, shared with the bundle reviewer."""
    with family.model_facing():
        topic, section = _handle(deps).topic(topic_id)
    dump = section.model_dump(mode="json")
    presets = [
        {
            "id": plot.id,
            "role": plot.role,
            "purpose": preset.purpose,
            "source": preset.source,
            "form": preset.form,
            "query": dict(preset.query),
        }
        for plot in section.plots
        if (preset := PRESETS.get(plot.id))
    ]
    return {
        "approach": dump["approach"],
        "trade_offs": dump["trade_offs"],
        "limitations": dump["limitations"],
        "id": topic.id,
        "title": topic.title,
        "question": topic.question,
        "when_to_use": topic.when_to_use,
        "methods": dump["methods"],
        "defaults": dump["defaults"],
        "presets": presets,
        "version_anchor": dump["version_anchor"],
    }


@effects.tool(toolset, touches=frozenset())
async def get_topic_card(ctx: RunContext[TurnDeps], topic_id: str) -> dict[str, Any]:
    """Open one topic card, how the model answers it, then its methods.

    Read `approach`, `trade_offs` and `limitations` before anything else and
    tell the user what the model cannot do. A topic with no section for the
    model is not covered there, do not carry it over.

    Args:
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_card_impl(ctx.deps, topic_id)


@effects.tool(toolset, touches=frozenset())
async def list_carriers(
    ctx: RunContext[TurnDeps],
) -> dict[CarrierBook, list[dict[str, str]]]:
    """List the carriers that cover this session's model, grouped by book.

    A carrier is a technology or demand the network can carry. Open one with
    `get_carrier` for its levers and boundary ladder.
    """
    rows: dict[CarrierBook, list[dict[str, str]]] = {b: [] for b in CARRIER_BOOKS}
    with family.model_facing():
        carriers = _handle(ctx.deps).carriers()
    for carrier in carriers:
        rows[carrier.book].append({"id": carrier.id, "title": carrier.title})
    return rows


async def get_carrier_impl(
    deps: TurnDeps, carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """The body of `get_carrier`, shared with the bundle reviewer."""
    with family.model_facing():
        carrier, section = _handle(deps).carrier(carrier_id, book)
    return {
        "id": carrier.id,
        "book": carrier.book,
        "title": carrier.title,
        "summary": carrier.summary,
        "when_to_use": carrier.when_to_use,
        "section": section.model_dump(mode="json", exclude={"model"}),
    }


@effects.tool(toolset, touches=frozenset())
async def get_carrier(
    ctx: RunContext[TurnDeps],
    carrier_id: str,
    book: CarrierBook | None = None,
) -> dict[str, Any]:
    """Fetch one carrier, as it applies to this session's model.

    `section` holds the out-of-the-box wiring, the config levers and the
    boundary ladder for the session's model only. Never apply a carrier to a
    model it has no section for.

    Args:
        carrier_id: The carrier's id from `list_carriers`.
        book: The carrier book, only needed when an id exists in several.
    """
    return await get_carrier_impl(ctx.deps, carrier_id, book)


async def get_method_impl(deps: TurnDeps, method_id: str) -> dict[str, Any]:
    """The body of `get_method`, shared with the bundle reviewer."""
    with family.model_facing():
        method, section = _handle(deps).method(method_id)
    return {
        "id": method.id,
        "title": method.title,
        "family": method.family,
        "what": method.what,
        "when_to_use": method.when_to_use,
        "notes": method.notes,
        "section": section.model_dump(mode="json", exclude={"model"}),
    }


@effects.tool(toolset, touches=frozenset())
async def get_method(ctx: RunContext[TurnDeps], method_id: str) -> dict[str, Any]:
    """Fetch one analysis method's spec, as it applies to this session's model.

    `section` holds what to execute, what it invalidates and how to judge the
    result for the session's model only.

    Args:
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps, method_id)


@effects.tool(toolset, touches=frozenset())
async def get_data_quality(ctx: RunContext[TurnDeps], country: str) -> dict[str, Any]:
    """Fetch a country's data-quality scorecard by two-letter ISO code (e.g. DE).

    Use it before making claims about a country's results, and pass on the
    weak spots it lists.

    Args:
        country: Two-letter ISO code.
    """
    with family.model_facing():
        card = _handle(ctx.deps).data_quality(country)
    return card.model_dump(mode="json", exclude_none=True)


@effects.tool(toolset, touches=frozenset())
async def get_input_figures(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the input files of this session's model worth drawing, with queries.

    Read it before placing input figures on a run board. Each row names a
    project-relative `path`, what it `shows`, the `question` it answers and the
    `query` that draws it. Substitute the run's name for `{run}`, a technology
    the row names for `{technology}` and the run's planning year for `{horizon}`;
    `describe_file` still confirms the names a file carries.
    """
    with family.model_facing():
        files = _handle(ctx.deps).input_files()
    return [file.model_dump(mode="json") for file in files]
