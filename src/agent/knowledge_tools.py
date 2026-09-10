"""Retrieval tools over the assistant's knowledge base.

The resolver in `agent.knowledge` hands back whole cards. These tools decide
what of a card the model is allowed to see, under two rules. One card per
call, never a top-k dump, so the model reads what it retrieved instead of
skimming ten near-matches. And the honest part of a card comes first, a topic
leads with `coverage`, `approach` and `pitfalls`. A model that never sees the
caveats writes confident nonsense about them.

Topics, carrier cards and methods are written for several models at once. A tool
returns only the section for the model in front of the user, so a topic's
coverage verdict is the verdict for that model and never a neighbour's, and an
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
from agent.knowledge import CarrierBook, KnowledgeError, Model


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
    """One topic card reduced to the model's section, coverage first."""
    root = knowledge_root(deps)
    with _model_facing():
        doc = knowledge.load_topic(root, topic_id)
    section = _section(doc, model)
    # coverage, approach and pitfalls come first on purpose, since the model
    # reads the mapping in order and the caveats have to land before the wiring.
    return {
        "coverage": section.get("coverage", "unknown"),
        "approach": section.get("approach", ""),
        "pitfalls": section.get("pitfalls") or [],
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
        "section": _section(doc, model),
    }


async def get_data_quality_impl(
    deps: TurnDeps, model: Model, country: str
) -> dict[str, Any]:
    """One country's data-quality scorecard, by ISO2 code."""
    code = country.strip()
    iso2_length = 2
    if len(code) != iso2_length or not code.isalpha():
        msg = (
            f"Pass a two-letter ISO 3166-1 country code, not {country!r} "
            "(Germany is DE, Nigeria is NG)."
        )
        raise ModelRetry(msg)
    root = knowledge_root(deps)
    with _model_facing():
        return knowledge.load_country(root, model, code)


# pypsa-eur is the default model in the interview text too; pypsa-earth is
# for geographies outside Europe.
DEFAULT_MODEL: Model = "pypsa-eur"
