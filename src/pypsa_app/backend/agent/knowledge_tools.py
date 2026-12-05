"""Retrieval tools over the assistant's knowledge base, one card per call,
and the card index that closes the stable instruction prefix.

Each tool reads the turn's bound `Knowledge` handle. A handle without a model
is general-only: every card is listed and uncovered. The card tools return the
composed card: the general concept, then the model's frontmatter and `##` prose,
one `##` heading per part: Approach, Trade-offs and Limitations for a topic;
Approach, Mechanism and Not covered for a carrier; What and Notes for a method.
"""

import logging
import re
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import (
    CARRIER_BOOKS,
    Carrier,
    CarrierBook,
    Knowledge,
    KnowledgeError,
    Method,
    Registry,
    Topic,
)
from pypsa_app.backend.agent import effects, family
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.family import model_facing
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.charts.presets import PRESETS
from pypsa_app.backend.services.models import model_listing

logger = logging.getLogger(__name__)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="knowledge")

# A sentence ends at . ! or ? followed by a capital, a digit or a bracket, so
# "e.g. the" stays one sentence.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")


def available(deps: TurnDeps) -> bool:
    """The retrieval tools show once the turn has a knowledge handle.

    A project without a model carries the general-only handle, so this holds.
    """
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


def _what(method: Method) -> str:
    """What a method does: the model's `What`, else the general concept."""
    return method.prose.get("What") or method.concept or ""


def card_index(knowledge: Knowledge) -> str:
    """One line per general card, an uncovered one marked for the handle's model.

    Without a model the index is the general tree.
    """
    mark = f" [no {knowledge.model} section]" if knowledge.model else ""

    def line(card: Topic | Carrier | Method, text: str) -> str:
        return f"- {text}{'' if card.covered else mark}"

    groups = {
        "Topics": [
            line(t, f"{t.id}: {t.title} — {_trigger(t.question)}")
            for t in knowledge.topics()
        ],
        "Carriers": [
            line(c, f"{c.id} [{c.book}]: {c.title} — {_trigger(c.summary)}")
            for c in knowledge.carriers()
        ],
        "Methods": [
            line(
                m,
                f"{m.id}: {m.title}{f' ({m.family})' if m.family else ''}"
                + (f" — {_trigger(what)}" if (what := _what(m)) else ""),
            )
            for m in knowledge.methods()
        ],
    }
    blocks = [
        "\n".join([f"{name}:", *lines]) for name, lines in groups.items() if lines
    ]
    if not blocks:
        return ""
    cards = "\n\n".join(blocks)
    if knowledge.model is None or knowledge.pin is None:
        return TREE.render("knowledge-index-general", cards=cards)
    return TREE.render(
        "knowledge-index", model=knowledge.model, pin=knowledge.pin, cards=cards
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


def _need_model(deps: TurnDeps, what: str) -> Knowledge:
    """The handle, or a tool error when the turn has no model: `what` is per model."""
    knowledge = _handle(deps)
    if knowledge.model is None:
        msg = f"No model is bound, so there are no {what}. Say so to the user."
        raise ModelRetry(msg)
    return knowledge


@effects.tool(toolset, touches=frozenset())
async def list_topics(ctx: RunContext[TurnDeps]) -> list[dict[str, str | bool]]:
    """List every knowledge-base topic, flagged when it covers this session's model.

    Each row carries the question the topic answers and `covered`, whether the
    session's model has a section for it (never true without a model). Start
    here when scoping a study.
    """
    with family.model_facing():
        return [
            {
                "id": topic.id,
                "title": topic.title,
                "question": topic.question,
                "covered": topic.covered,
            }
            for topic in _handle(ctx.deps).topics()
        ]


def _uncovered(knowledge: Knowledge, text: str) -> dict[str, Any]:
    """The concept of a card the bound model has no section for, with the note."""
    if knowledge.model is None:
        note = (
            "No model is bound, so this card has no model section; answer from "
            "the concept and say there are no model specifics."
        )
    else:
        note = (
            f"{knowledge.model} has no section for this card; answer from the "
            "concept and say the model has no specifics."
        )
    return {"card": text, "presets": [], "note": note}


async def get_topic_card_impl(deps: TurnDeps, topic_id: str) -> dict[str, Any]:
    """The body of `get_topic_card`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        topic, section = knowledge.topic(topic_id, strict=False)
    if section is None:
        return _uncovered(knowledge, topic.text)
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
    return {"card": topic.text, "presets": presets}


@effects.tool(toolset, touches=frozenset())
async def get_topic_card(ctx: RunContext[TurnDeps], topic_id: str) -> dict[str, Any]:
    """Open one topic card, how the model answers it, then its methods.

    `card` is the composed card: the concept, then the model's frontmatter and
    `##` prose. In the model's prose, read
    Approach, Trade-offs and Limitations first and tell the user what the model
    cannot do. `presets` are the plots the card names that have a preset. A topic
    with no section for the model is not covered there, do not carry it over.

    Args:
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_card_impl(ctx.deps, topic_id)


@effects.tool(toolset, touches=frozenset())
async def list_carriers(
    ctx: RunContext[TurnDeps],
) -> dict[CarrierBook, list[dict[str, str | bool]]]:
    """List every carrier, grouped by book, flagged when it covers this session's model.

    A carrier is a technology or demand the network can carry. `covered` says
    whether the session's model has a section for it. Open one with
    `get_carrier` for its levers and boundary ladder.
    """
    rows: dict[CarrierBook, list[dict[str, str | bool]]] = {
        b: [] for b in CARRIER_BOOKS
    }
    with family.model_facing():
        carriers = _handle(ctx.deps).carriers()
    for carrier in carriers:
        rows[carrier.book].append(
            {"id": carrier.id, "title": carrier.title, "covered": carrier.covered}
        )
    return rows


async def get_carrier_impl(
    deps: TurnDeps, carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """The body of `get_carrier`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        carrier, section = knowledge.carrier(carrier_id, book, strict=False)
    if section is None:
        return _uncovered(knowledge, carrier.text)
    return {"card": carrier.text}


@effects.tool(toolset, touches=frozenset())
async def get_carrier(
    ctx: RunContext[TurnDeps],
    carrier_id: str,
    book: CarrierBook | None = None,
) -> dict[str, Any]:
    """Fetch one carrier, as it applies to this session's model.

    `card` is the composed card: the concept, then the model's frontmatter and
    `##` prose. In the model's prose, read
    Approach, Mechanism and Not covered, then the frontmatter's levers and
    boundary ladder for that model. Never apply a carrier to a model it has no
    section for.

    Args:
        carrier_id: The carrier's id from `list_carriers`.
        book: The carrier book, only needed when an id exists in several.
    """
    return await get_carrier_impl(ctx.deps, carrier_id, book)


async def get_method_impl(deps: TurnDeps, method_id: str) -> dict[str, Any]:
    """The body of `get_method`, shared with the bundle reviewer."""
    knowledge = _handle(deps)
    with family.model_facing():
        method, section = knowledge.method(method_id, strict=False)
    if section is None:
        return _uncovered(knowledge, method.text)
    return {"card": method.text}


@effects.tool(toolset, touches=frozenset())
async def get_method(ctx: RunContext[TurnDeps], method_id: str) -> dict[str, Any]:
    """Fetch one analysis method's spec, as it applies to this session's model.

    `card` is the composed card: the concept, then the model's frontmatter and
    `##` prose. In the model's prose, read
    What and Notes, then the frontmatter's execution, invalidates and success
    metric for that model.

    Args:
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps, method_id)


@effects.tool(toolset, touches=frozenset())
async def get_quantity(ctx: RunContext[TurnDeps], quantity_id: str) -> dict[str, Any]:
    """Read one quantity a topic needs and how this session's model yields it.

    `quantity` is model-free: its unit, the columns of its table (after `run`,
    `weather_year`, `horizon`) and its definition. `recipe` is how the model's
    solved files yield it: `how`, the `code` of its function and the `caveats`
    to pass on with the numbers; `None` with a `note` when the model has none.

    Args:
        quantity_id: The quantity's id, as a topic or a config's `provides` names it.
    """
    knowledge = _handle(ctx.deps)
    with model_facing():
        quantity, recipe = knowledge.quantity(quantity_id)
    found: dict[str, Any] = {
        "quantity": quantity.model_dump(mode="json"),
        "recipe": None if recipe is None else recipe.model_dump(mode="json"),
    }
    if recipe is None:
        found["note"] = (
            f"{knowledge.model} has no recipe for this quantity."
            if knowledge.model
            else "No model is bound, so there is no recipe."
        )
    return found


@effects.tool(toolset, touches=frozenset())
async def get_data_quality(
    ctx: RunContext[TurnDeps], country: str, family: str | None = None
) -> dict[str, Any]:
    """Read how well the model's input data covers a country (two-letter ISO code).

    Without `family`: the grade of each dataset family and the datasets graded
    D (`absent`), each with its family and what is missing. With `family`: that
    family's grade and each of its datasets with grade and detail.

    A C is a borrowed number the model routinely runs on: never raise it on its
    own. Raise a D only when the question rests on that dataset, naming the
    dataset, not the family. Give no letter grades unless the user asks.

    Args:
        country: Two-letter ISO code.
        family: A family id from the result without it, to see its datasets.
    """
    knowledge = _need_model(ctx.deps, "data-quality scorecards")
    with model_facing():
        card = knowledge.data_quality(country)
    families = {
        name: entry if isinstance(entry, dict) else {}
        for name, entry in card.families.items()
    }
    datasets = {
        name: entry if isinstance(entry, dict) else {}
        for name, entry in card.datasets.items()
    }
    head = {"country": card.country, "name": card.name}
    if family is None:
        owner = {
            dataset: name
            for name, entry in families.items()
            for dataset in (entry.get("detail") or {})
        }
        return {
            **head,
            "families": {name: entry.get("grade") for name, entry in families.items()},
            "absent": [
                {
                    "dataset": dataset,
                    "family": owner.get(dataset),
                    "detail": entry.get("detail"),
                }
                for dataset, entry in datasets.items()
                if entry.get("grade") == "D"
            ],
        }
    if family not in families:
        msg = (
            f"{card.country} has no data-quality family {family!r}; "
            f"families: {', '.join(sorted(families))}."
        )
        raise ModelRetry(msg)
    members = families[family].get("detail") or {}
    return {
        **head,
        "family": family,
        "grade": families[family].get("grade"),
        "datasets": [
            {
                "dataset": dataset,
                "grade": datasets.get(dataset, {}).get("grade", grade),
                "detail": datasets.get(dataset, {}).get("detail"),
            }
            for dataset, grade in members.items()
        ],
    }


@effects.tool(toolset, touches=frozenset())
async def get_input_figures(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the input files of this session's model worth drawing, with queries.

    Read it before placing input figures on a run board. Each row names a
    project-relative `path`, what it `shows`, the `question` it answers and the
    `query` that draws it. Substitute the run's name for `{run}`, a technology
    the row names for `{technology}` and the run's planning year for `{horizon}`;
    `describe_file` still confirms the names a file carries.
    """
    knowledge = _need_model(ctx.deps, "input figures")
    with family.model_facing():
        files = knowledge.input_files()
    return [file.model_dump(mode="json") for file in files]


@effects.tool(toolset, touches=frozenset())
async def list_models(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List every model in the registry with its description and coverage.

    Each row carries the model's id, name, status, card fields (scope,
    resolution, sectors, license, repository), its pinned ref, how many cards
    and country scorecards it has, and `default`, whether it is the model a new
    project falls back to. Use it when the user asks which models exist or
    which one fits.
    """
    with family.model_facing():
        listing = model_listing(Registry.open(_handle(ctx.deps).root))
    return [
        {**model.model_dump(mode="json"), "default": model.id == listing.default_model}
        for model in listing.models
    ]
