"""Retrieval tools over the assistant's knowledge base.

The resolver in `agent.knowledge` hands back whole cards. These tools decide
what of a card the model is allowed to see, under two rules. One card per
call, never a top-k dump, so the model reads what it retrieved instead of
skimming ten near-matches. And the honest part of a card comes first, a topic
leads with `approach`, `trade_offs` and `limitations`. A model that never sees
the trade-offs designs a study around nothing, and one that never sees the
limitations writes confident nonsense about them.

Topics, carrier cards and methods are written for several models at once. A tool
returns only the section for the model in front of the user, so a topic's
limitations are the limitations for that model and never a neighbour's, and an
earth-only carrier list can never be read as advice about a eur network.

These are the implementations behind the scoper's tools (`agent.scoper`);
the consultant itself never reads a card. The knowledge config names the root
the app ships the cards at, and a root without them is reported by the
resolver on the first read.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry

from agent import knowledge
from agent.deps import TurnDeps
from agent.knowledge import ALL_COUNTRIES, CarrierBook, Countries, KnowledgeError, Model

# Up to this many countries the brief gets one card each; beyond it, a
# per-family roll-up (the base holds 34 pypsa-eur cards and ~160 earth ones).
_PER_COUNTRY_CARDS_MAX = 5
_GRADE_ORDER = "ABCD"
_ISO2_LEN = 2


@contextmanager
def _model_facing() -> Iterator[None]:
    """Turn a resolver failure into a retry the model can act on.

    `KnowledgeError` messages are written for the model, naming the call to
    make next and carrying no path, so they are passed through verbatim.
    """
    try:
        yield
    except KnowledgeError as e:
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


def _section(doc: dict[str, Any], model: Model) -> dict[str, Any]:
    """The card's section for one model, or a retry naming the models it covers."""
    try:
        return knowledge.model_section(doc, model)
    except KnowledgeError as e:
        covered = [
            entry.get("model")
            for entry in doc.get("models") or []
            if isinstance(entry, dict) and entry.get("model")
        ]
        have = ", ".join(str(name) for name in covered) or "no models"
        msg = f"{e}. It covers: {have}. Do not carry it over to {model}."
        raise ModelRetry(msg) from e


async def list_topics_impl(deps: TurnDeps, model: Model) -> list[dict[str, Any]]:
    """Topic summary rows for a model, sorted by id."""
    root = knowledge_root(deps)
    with _model_facing():
        return knowledge.list_topics(root, model)


async def get_topic_card_impl(
    deps: TurnDeps, model: Model, topic_id: str
) -> dict[str, Any]:
    """One topic card reduced to the model's section, approach and trade-offs first."""
    root = knowledge_root(deps)
    with _model_facing():
        doc = knowledge.load_topic(root, topic_id)
    section = _section(doc, model)
    # approach, trade_offs and limitations come first on purpose, since the
    # model reads the mapping in order and the study's design choices have
    # to land before the wiring.
    return {
        "approach": section.get("approach", ""),
        "trade_offs": section.get("trade_offs") or [],
        "limitations": section.get("limitations") or [],
        "id": doc.get("id", topic_id),
        "title": doc.get("title", ""),
        "question": doc.get("question", ""),
        "when_to_use": doc.get("when_to_use") or [],
        "methods": section.get("methods") or [],
        "defaults": section.get("defaults") or [],
        "plots": section.get("plots") or [],
        "version_anchor": section.get("version_anchor") or {},
    }


async def list_carriers_impl(
    deps: TurnDeps, model: Model
) -> dict[str, list[dict[str, str]]]:
    """Carrier cards with a section for the model, id and title, grouped by book."""
    root = knowledge_root(deps)
    with _model_facing():
        return knowledge.list_carriers(root, model)


async def get_carrier_impl(
    deps: TurnDeps, model: Model, carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """One carrier card, reduced to the requested model's section."""
    root = knowledge_root(deps)
    with _model_facing():
        doc, path = knowledge.locate_carrier(root, carrier_id, book)
    return {
        "id": doc.get("id", carrier_id),
        "book": path.parent.name,
        "title": doc.get("title", ""),
        "summary": doc.get("summary", ""),
        "when_to_use": doc.get("when_to_use", ""),
        "section": _section(doc, model),
    }


async def get_method_impl(
    deps: TurnDeps, model: Model, method_id: str
) -> dict[str, Any]:
    """One method spec, reduced to the requested model's section."""
    root = knowledge_root(deps)
    with _model_facing():
        doc = knowledge.load_method(root, method_id)
    return {
        "id": doc.get("id", method_id),
        "title": doc.get("title", ""),
        "family": doc.get("family", ""),
        "what": doc.get("what", ""),
        "when_to_use": doc.get("when_to_use", ""),
        # The card's own guidance, relayed verbatim into the brief: what the
        # consultant settles a key against when the card is the grounding.
        "notes": str(doc.get("notes") or ""),
        "section": _section(doc, model),
    }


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


def _family_grades(doc: dict[str, Any]) -> dict[str, str]:
    """A card's grade per data family (A native ... D absent)."""
    families = doc.get("families") or {}
    return {
        str(name): str(entry.get("grade", ""))
        if isinstance(entry, dict)
        else str(entry)
        for name, entry in families.items()
    }


def _grade_rank(grade: str) -> int:
    return _GRADE_ORDER.index(grade) if grade in _GRADE_ORDER else len(_GRADE_ORDER)


async def get_data_quality_impl(
    deps: TurnDeps, model: Model, countries: Countries
) -> dict[str, Any]:
    """The study's countries' data quality, by data family.

    Up to `_PER_COUNTRY_CARDS_MAX` countries get one card each (name and
    family grades); a larger set, or `all`, gets one roll-up per family: the
    worst grade across the set and the countries at each grade.
    """
    root = knowledge_root(deps)
    wanted = normalize_countries(countries)
    with _model_facing():
        codes = resolve_countries(root, model, wanted)
        cards = {code: knowledge.load_country(root, model, code) for code in codes}
    grades = {code: _family_grades(doc) for code, doc in cards.items()}
    if len(codes) <= _PER_COUNTRY_CARDS_MAX:
        return {
            "countries": codes,
            "cards": {
                code: {"name": cards[code].get("name", code), "families": grades[code]}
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
    return {"countries": codes, "families": families}


# pypsa-eur is the default model in the interview text too; pypsa-earth is
# for geographies outside Europe.
DEFAULT_MODEL: Model = "pypsa-eur"
