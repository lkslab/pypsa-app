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
the consultant itself never reads a card. Each call first makes sure the
checkout is on disk. That check shells out to git, so it runs in a thread
and, once a root has been verified in this process, not again.
"""

import asyncio
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry

from agent import knowledge
from agent.deps import TurnDeps
from agent.knowledge import CarrierBook, KnowledgeError, Model

# Roots this process has already fetched, so the git check is paid once.
_ready: set[str] = set()

# One fetch at a time. pydantic-ai runs a turn's tool calls concurrently and the
# instructions steer the model to open with two of these, which on a cold
# process would otherwise put two git checkouts on the same working tree. A
# single lock is enough, since there is one root per process. It is created
# per event loop because an asyncio.Lock binds to the loop that first contends
# for it, and the test suite runs a loop per test.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


@contextmanager
def _model_facing() -> Iterator[None]:
    """Turn a resolver failure into a retry the model can act on.

    `KnowledgeError` messages are written for the model, naming the call to
    make next and carrying no path or token, so they are passed through
    verbatim.
    """
    try:
        yield
    except KnowledgeError as e:
        raise ModelRetry(str(e)) from e


def _fetch_lock() -> asyncio.Lock:
    """The fetch lock for the running loop, created on first use."""
    loop = asyncio.get_running_loop()
    lock = _locks.get(loop)
    if lock is None:
        lock = _locks[loop] = asyncio.Lock()
    return lock


async def ensure_root(deps: TurnDeps) -> Path:
    """The knowledge checkout for this turn, fetched if this process has not yet.

    Callers check ``deps.knowledge`` before calling this, so the missing-config
    branch below is a defensive fallback, never the expected path.
    """
    config = deps.knowledge
    if config is None:  # pragma: no cover, callers check deps.knowledge first
        msg = "The knowledge base is not available in this session."
        raise ModelRetry(msg)
    root = Path(config.root)
    if config.root in _ready:
        return root
    if not config.pinned:
        # An operator's working checkout: read in place, never fetch or reset,
        # so uncommitted card edits survive the first tool call.
        if not knowledge.is_checkout(root):
            msg = "The knowledge base directory has no topics."
            raise ModelRetry(msg)
        _ready.add(config.root)
        return root
    async with _fetch_lock():
        # Whoever waited here may have been waiting for this very root.
        if config.root in _ready:
            return root
        with _model_facing():
            root = await asyncio.to_thread(
                knowledge.ensure_knowledge, root, config.token
            )
        _ready.add(config.root)
    return root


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
    root = await ensure_root(deps)
    with _model_facing():
        return knowledge.list_topics(root, model)


async def get_topic_card_impl(
    deps: TurnDeps, model: Model, topic_id: str
) -> dict[str, Any]:
    """One topic card reduced to the model's section, coverage first."""
    root = await ensure_root(deps)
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
    root = await ensure_root(deps)
    with _model_facing():
        return knowledge.list_carriers(root, model)


async def get_carrier_impl(
    deps: TurnDeps, model: Model, carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """One carrier card, reduced to the requested model's section."""
    root = await ensure_root(deps)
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
    root = await ensure_root(deps)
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
    root = await ensure_root(deps)
    with _model_facing():
        return knowledge.load_country(root, model, code)


# pypsa-eur is the default model in the interview text too; pypsa-earth is
# for geographies outside Europe.
DEFAULT_MODEL: Model = "pypsa-eur"
