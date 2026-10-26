"""Retrieval tools over the assistant's knowledge base.

`agent_contract.knowledge` loads typed cards and `agent.projections` decides what of a
card the model is allowed to see. These tools are the thin layer between the
two: find the turn's knowledge root, run one projection, and turn a loader
failure into a retry. One card per call, never a top-k dump.

Topics, carriers and methods are written for several models at once. A tool
returns only the section for the model in front of the user, so an earth-only
carrier can never be read as advice about a eur network.

The whole toolset is hidden when the turn carries no knowledge config. The
config names the root the app ships the cards at, and a root without them is
reported by the loader on the first read.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent_contract import knowledge
from agent_contract.knowledge import (
    ALL_COUNTRIES,
    CarrierBook,
    Countries,
    KnowledgeError,
    Model,
)
from pypsa_app.backend.agent import effects, projections
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.registry import RegistryError

knowledge_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _knowledge_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the retrieval tools unless the turn's workflow has a knowledge model."""
    knowledge = ctx.deps.knowledge
    return tool_def if knowledge is not None and knowledge.model is not None else None


@contextmanager
def _model_facing() -> Iterator[None]:
    """Turn a loader failure into a retry the model can act on.

    `KnowledgeError` and `RegistryError` messages are written for the model,
    naming the call to make next and carrying no path, so they are passed
    through verbatim.
    """
    try:
        yield
    except (KnowledgeError, RegistryError) as e:
        raise ModelRetry(str(e)) from e


def knowledge_root(deps: TurnDeps) -> Path:
    """The knowledge root for this turn.

    Callers check ``deps.knowledge`` before calling this, so the missing-config
    branch below is a defensive fallback, never the expected path.
    """
    config = deps.knowledge
    if config is None:  # pragma: no cover, callers check deps.knowledge first
        msg = "The knowledge base is not available in this session."
        raise ModelRetry(msg)
    return Path(config.root)


def _model(deps: TurnDeps, model: Model | None) -> Model:
    """The model a tool call targets: the caller's, else the session's own."""
    if model is not None:
        return model
    if deps.knowledge is None or deps.knowledge.model is None:  # pragma: no cover
        # the toolset hides without a knowledge model
        msg = "The knowledge base is not available in this session."
        raise ModelRetry(msg)
    return deps.knowledge.model


async def list_topics_impl(deps: TurnDeps, model: Model) -> list[dict[str, str]]:
    """Topic summary rows for a model."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.topic_rows(root, model)


async def get_topic_card_impl(
    deps: TurnDeps, model: Model, topic_id: str
) -> dict[str, Any]:
    """One topic card, approach and limits first."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.topic_card(root, model, topic_id)


async def list_carriers_impl(
    deps: TurnDeps, model: Model
) -> dict[CarrierBook, list[dict[str, str]]]:
    """Carrier summary rows for a model, grouped by book."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.carrier_rows(root, model)


async def get_carrier_impl(
    deps: TurnDeps, model: Model, carrier_id: str, book: CarrierBook | None
) -> dict[str, Any]:
    """One carrier card, reduced to the requested model's section."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.carrier_card(root, model, carrier_id, book)


async def get_method_impl(
    deps: TurnDeps, model: Model, method_id: str
) -> dict[str, Any]:
    """One method spec, reduced to the requested model's section."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.method_card(root, model, method_id)


async def get_data_quality_impl(
    deps: TurnDeps, model: Model, country: str
) -> dict[str, Any]:
    """One country's data-quality scorecard, by ISO2 code."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.data_quality_card(root, model, country)


# Up to this many countries the brief gets one card each; beyond it, a
# per-family roll-up (the base holds 34 pypsa-eur cards and ~160 earth ones).
_PER_COUNTRY_CARDS_MAX = 5
_GRADE_ORDER = "ABCD"
_ISO2_LEN = 2


def normalize_countries(countries: Countries) -> Countries:
    """`all`, or the ISO-2 codes upper-cased and deduplicated; a retry otherwise."""
    if isinstance(countries, str):
        if countries.strip().lower() == ALL_COUNTRIES:
            return ALL_COUNTRIES
        msg = (
            f"Pass {ALL_COUNTRIES!r} for every country the model covers, or a "
            f"list of two-letter ISO 3166-1 codes, not {countries!r}."
        )
        raise ModelRetry(msg)
    codes: list[str] = []
    for raw in countries:
        code = raw.strip().upper()
        if len(code) != _ISO2_LEN or not code.isalpha():
            msg = (
                f"Pass two-letter ISO 3166-1 country codes, not {raw!r} "
                "(Germany is DE, Nigeria is NG)."
            )
            raise ModelRetry(msg)
        if code not in codes:
            codes.append(code)
    if not codes:
        msg = (
            f"Pass {ALL_COUNTRIES!r} for every country the model covers, or at "
            "least one two-letter ISO 3166-1 code."
        )
        raise ModelRetry(msg)
    return codes


def render_countries(countries: Countries) -> str:
    """The countries line of a dispatch prompt."""
    if countries == ALL_COUNTRIES:
        return "all (every country the model covers)"
    return ", ".join(countries)


def resolve_countries(root: Path, model: Model, countries: Countries) -> list[str]:
    """The codes a study covers, `all` resolved through the model's cards."""
    if countries == ALL_COUNTRIES:
        codes = knowledge.list_countries(root, model)
        if not codes:
            msg = f"No data quality cards for {model}"
            raise KnowledgeError(msg)
        return codes
    return list(countries)


def _family_grades(card: knowledge.DataQuality) -> dict[str, str]:
    """A card's grade per data family (A native ... D absent)."""
    return {
        str(name): str(entry.get("grade", ""))
        if isinstance(entry, dict)
        else str(entry)
        for name, entry in card.families.items()
    }


def _absent_datasets(card: knowledge.DataQuality) -> dict[str, dict[str, str]]:
    """Per family, the datasets graded D and what silently disappears with
    each, so a flag names the gap and not the whole family: an industry family
    graded D for want of ammonia plants says nothing about steel."""
    absent: dict[str, dict[str, str]] = {}
    for family, entry in card.families.items():
        detail = entry.get("detail") if isinstance(entry, dict) else None
        if not isinstance(detail, dict):
            continue
        for dataset, grade in detail.items():
            if str(grade) != "D":
                continue
            info = card.datasets.get(dataset)
            what = info.get("detail", "") if isinstance(info, dict) else ""
            absent.setdefault(str(family), {})[str(dataset)] = str(what)
    return absent


def _grade_rank(grade: str) -> int:
    return _GRADE_ORDER.index(grade) if grade in _GRADE_ORDER else len(_GRADE_ORDER)


async def study_data_quality_impl(
    deps: TurnDeps, model: Model, countries: Countries
) -> dict[str, Any]:
    """The study's countries' data quality, by data family.

    Up to `_PER_COUNTRY_CARDS_MAX` countries get one card each (name, family
    grades and, under `absent`, each D family's absent datasets with what
    disappears); a larger set, or `all`, gets one roll-up per family: the
    worst grade across the set, the countries at each grade and, under
    `absent`, the countries missing each absent dataset.
    """
    root = knowledge_root(deps)
    wanted = normalize_countries(countries)
    with _model_facing():
        codes = resolve_countries(root, model, wanted)
        cards = {code: knowledge.load_data_quality(root, model, code) for code in codes}
    grades = {code: _family_grades(card) for code, card in cards.items()}
    absent = {code: _absent_datasets(card) for code, card in cards.items()}
    if len(codes) <= _PER_COUNTRY_CARDS_MAX:
        return {
            "countries": codes,
            "cards": {
                code: {
                    "name": cards[code].name,
                    "families": grades[code],
                    **({"absent": absent[code]} if absent[code] else {}),
                }
                for code in codes
            },
        }
    families: dict[str, dict[str, Any]] = {}
    for code in codes:
        for name, grade in grades[code].items():
            entry = families.setdefault(name, {"worst": grade, "by_grade": {}})
            if _grade_rank(grade) > _grade_rank(entry["worst"]):
                entry["worst"] = grade
            entry["by_grade"].setdefault(grade, []).append(code)
        for name, datasets in absent[code].items():
            missing = families[name].setdefault("absent", {})
            for dataset in datasets:
                missing.setdefault(dataset, []).append(code)
    return {"countries": codes, "families": families}


def family_grades(quality: dict[str, Any]) -> dict[str, str]:
    """The worst grade per data family in a `study_data_quality_impl` result,
    whichever form it took: one card per country, or the per-family roll-up."""
    families = quality.get("families")
    if isinstance(families, dict):
        return {
            str(name): str(entry.get("worst", "")) if isinstance(entry, dict) else ""
            for name, entry in families.items()
        }
    worst: dict[str, str] = {}
    cards = quality.get("cards")
    for card in (cards or {}).values() if isinstance(cards, dict) else []:
        grades = card.get("families") if isinstance(card, dict) else None
        for name, grade in (grades or {}).items():
            current = worst.get(str(name))
            if current is None or _grade_rank(str(grade)) > _grade_rank(current):
                worst[str(name)] = str(grade)
    return worst


# pypsa-eur is the default model in the interview text too; pypsa-earth is
# for geographies outside Europe. Without a default the model has been
# calling `list_topics` bare and burning a retry on the validation error.
DEFAULT_MODEL: Model = "pypsa-eur"


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def list_topics(
    ctx: RunContext[TurnDeps], model: Model | None = None
) -> list[dict[str, str]]:
    """List the knowledge-base topics that cover a model.

    Each row carries the question the topic answers. Start here when scoping
    a study.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
    """
    return await list_topics_impl(ctx.deps, _model(ctx.deps, model))


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def get_topic_card(
    ctx: RunContext[TurnDeps], topic_id: str, model: Model | None = None
) -> dict[str, Any]:
    """Open one topic card, how the model answers it, then its methods.

    Read `approach`, `trade_offs` and `limitations` before anything else and
    tell the user what the model cannot do. A topic with no section for the
    model is not covered there, do not carry it over.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_card_impl(ctx.deps, _model(ctx.deps, model), topic_id)


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def list_carriers(
    ctx: RunContext[TurnDeps], model: Model | None = None
) -> dict[CarrierBook, list[dict[str, str]]]:
    """List the carriers that cover a model, grouped by book.

    A carrier is a technology or demand the network can carry. Open one with
    `get_carrier` for its levers and boundary ladder.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
    """
    return await list_carriers_impl(ctx.deps, _model(ctx.deps, model))


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def get_carrier(
    ctx: RunContext[TurnDeps],
    carrier_id: str,
    book: CarrierBook | None = None,
    model: Model | None = None,
) -> dict[str, Any]:
    """Fetch one carrier, as it applies to this model.

    `section` holds the out-of-the-box wiring, the config levers and the
    boundary ladder for the requested model only. Never apply a carrier to a
    model it has no section for.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
        carrier_id: The carrier's id from `list_carriers`.
        book: The carrier book, only needed when an id exists in several.
    """
    return await get_carrier_impl(ctx.deps, _model(ctx.deps, model), carrier_id, book)


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def get_method(
    ctx: RunContext[TurnDeps], method_id: str, model: Model | None = None
) -> dict[str, Any]:
    """Fetch one analysis method's spec, as it applies to this model.

    `section` holds what to execute, what it invalidates and how to judge the
    result for the requested model only.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps, _model(ctx.deps, model), method_id)


@effects.tool(knowledge_toolset, touches=frozenset(), prepare=_knowledge_enabled)
async def get_data_quality(
    ctx: RunContext[TurnDeps], country: str, model: Model | None = None
) -> dict[str, Any]:
    """Fetch a country's data-quality scorecard by two-letter ISO code (e.g. DE).

    Use it before making claims about a country's results, and pass on the
    weak spots it lists.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
        country: Two-letter ISO code.
    """
    return await get_data_quality_impl(ctx.deps, _model(ctx.deps, model), country)
