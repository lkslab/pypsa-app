"""Retrieval tools over the assistant's knowledge base.

The resolver in `agent.knowledge` hands back whole cards. These tools decide
what of a card the model is allowed to see, under two rules. One card per
call, never a top-k dump, so the model reads what it retrieved instead of
skimming ten near-matches. And the honest part of a card comes first, a topic
leads with `coverage` and `gap_assessment`, a v1 topic says outright that it
cannot scope a study, and a draft method says it is not a promise. A model
that never sees the caveats writes confident nonsense about them.

Recipes and methods are written for several models at once. A tool returns
only the section for the model in front of the user, so an earth-only carrier
list can never be read as advice about a eur network.

The whole toolset is hidden when the turn carries no knowledge config, and each
call first makes sure the checkout is on disk. That check shells out to git, so
it runs in a thread and, once a root has been verified in this process, not
again.
"""

import asyncio
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent import knowledge
from agent.deps import TurnDeps
from agent.knowledge import KnowledgeError, Model, RecipeBook

V1_TOPIC_NOTE = (
    "This topic has no v2 wiring yet and cannot scope a study. Say so and stop."
)
DRAFT_METHOD_NOTE = "Draft on this model: it does not exist for promises to the user."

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

knowledge_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _knowledge_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the retrieval tools unless the turn carries a knowledge config."""
    return tool_def if ctx.deps.knowledge is not None else None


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
    """Topic summary rows for a model, ranked."""
    root = await ensure_root(deps)
    with _model_facing():
        return knowledge.list_topics(root, model)


async def get_topic_card_impl(
    deps: TurnDeps, model: Model, topic_id: str
) -> dict[str, Any]:
    """One topic card, coverage first, with v1 cards flagged unusable."""
    root = await ensure_root(deps)
    with _model_facing():
        doc = knowledge.load_topic(root, model, topic_id)
    # coverage and gap_assessment come first on purpose, since the model reads
    # the mapping in order and what is missing has to land before the wiring.
    card: dict[str, Any] = {
        "coverage": doc.get("coverage", "unknown"),
        "gap_assessment": doc.get("gap_assessment", ""),
        "id": doc.get("id", topic_id),
        "title": doc.get("title", ""),
        "rank": doc.get("rank", 0),
        "schema_version": doc.get("schema_version", 1),
    }
    if card["schema_version"] < 2:  # noqa: PLR2004 v1 is the only other version
        return card | {"usable": False, "note": V1_TOPIC_NOTE}
    return card | {
        "question": doc.get("question", ""),
        "when_to_use": doc.get("when_to_use", ""),
        "recipes": doc.get("recipes") or [],
        "methods": doc.get("methods") or [],
        "defaults": doc.get("defaults") or {},
        "plots": doc.get("plots") or [],
        "version_anchor": doc.get("version_anchor", ""),
    }


async def get_recipe_impl(
    deps: TurnDeps, model: Model, book: RecipeBook, recipe_id: str
) -> dict[str, Any]:
    """One recipe card, reduced to the requested model's section."""
    root = await ensure_root(deps)
    with _model_facing():
        doc = knowledge.load_recipe(root, model, book, recipe_id)
    return {
        "id": doc.get("id", recipe_id),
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
        doc = knowledge.load_method(root, model, method_id)
    status = str(doc.get("status", "draft"))
    spec = {
        "id": doc.get("id", method_id),
        "title": doc.get("title", ""),
        "family": doc.get("family", ""),
        "what": doc.get("what", ""),
        "when_to_use": doc.get("when_to_use", ""),
        "status": status,
        "section": _section(doc, model),
    }
    # Anything not explicitly verified is treated as a draft, since an
    # unrecognised status is a reason to hedge, not to stay silent.
    if status != "verified":
        spec["note"] = DRAFT_METHOD_NOTE
    return spec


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
# for geographies outside Europe. Without a default the model has been
# calling `list_topics` bare and burning a retry on the validation error.
DEFAULT_MODEL: Model = "pypsa-eur"


@knowledge_toolset.tool(prepare=_knowledge_enabled)
async def list_topics(
    ctx: RunContext[TurnDeps], model: Model = DEFAULT_MODEL
) -> list[dict[str, Any]]:
    """List the knowledge-base topics for a model, best-covered first.

    Each row carries the topic's coverage, so you can see before opening a card
    whether the topic is actually wired up. Start here when scoping a study.

    Args:
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
    """
    return await list_topics_impl(ctx.deps, model)


@knowledge_toolset.tool(prepare=_knowledge_enabled)
async def get_topic_card(
    ctx: RunContext[TurnDeps], topic_id: str, model: Model = DEFAULT_MODEL
) -> dict[str, Any]:
    """Open one topic card, its coverage and gaps, then its recipes and methods.

    Read `coverage` and `gap_assessment` before anything else and tell the user
    what is not covered. A card with `usable: false` cannot scope a study.

    Args:
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        topic_id: The topic's id from `list_topics`.
    """
    return await get_topic_card_impl(ctx.deps, model, topic_id)


@knowledge_toolset.tool(prepare=_knowledge_enabled)
async def get_recipe(
    ctx: RunContext[TurnDeps],
    book: RecipeBook,
    recipe_id: str,
    model: Model = DEFAULT_MODEL,
) -> dict[str, Any]:
    """Fetch one recipe from a book, as it applies to this model.

    `section` holds the components, carriers and config keys for the requested
    model only. Never apply a recipe to a model it has no section for.

    Args:
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        book: The recipe book the topic card names.
        recipe_id: The recipe's id from the topic card.
    """
    return await get_recipe_impl(ctx.deps, model, book, recipe_id)


@knowledge_toolset.tool(prepare=_knowledge_enabled)
async def get_method(
    ctx: RunContext[TurnDeps], method_id: str, model: Model = DEFAULT_MODEL
) -> dict[str, Any]:
    """Fetch one analysis method's spec, as it applies to this model.

    `section` holds the statistic and grouping to compute. A method whose
    status is not `verified` carries a note, repeat that caveat to the user.

    Args:
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        method_id: The method's id from the topic card.
    """
    return await get_method_impl(ctx.deps, model, method_id)


@knowledge_toolset.tool(prepare=_knowledge_enabled)
async def get_data_quality(
    ctx: RunContext[TurnDeps], country: str, model: Model = DEFAULT_MODEL
) -> dict[str, Any]:
    """Fetch a country's data-quality scorecard by two-letter ISO code (e.g. DE).

    Use it before making claims about a country's results, and pass on the
    weak spots it lists.

    Args:
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        country: Two-letter ISO code.
    """
    return await get_data_quality_impl(ctx.deps, model, country)
