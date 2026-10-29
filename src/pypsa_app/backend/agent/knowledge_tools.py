"""Retrieval tools over the assistant's knowledge base, one card per call.

`agent.projections` decides what of a card the model sees. These tools find the
turn's knowledge root, run one projection and turn a loader failure into a retry.
A tool returns only the section for the model in front of the user, so an
earth-only carrier is never read as advice about a eur network.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent_contract.knowledge import CarrierBook, KnowledgeError, Model
from pypsa_app.backend.agent import effects, family, projections
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.registry import RegistryError

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="knowledge")


def available(deps: TurnDeps) -> bool:
    """The retrieval tools show only when the turn's workflow has a knowledge model."""
    return deps.knowledge is not None and deps.knowledge.model is not None


instructions = family.instructions(toolset, available)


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


def _knowledge_root(deps: TurnDeps) -> Path:
    """The knowledge root, a retry when the turn has no knowledge config."""
    config = deps.knowledge
    if config is None:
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


@effects.tool(toolset, touches=frozenset())
async def list_topics(
    ctx: RunContext[TurnDeps], model: Model | None = None
) -> list[dict[str, str]]:
    """List the knowledge-base topics that cover a model.

    Each row carries the question the topic answers. Start here when scoping
    a study.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
    """
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.topic_rows(root, model)


@effects.tool(toolset, touches=frozenset())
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
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.topic_card(root, model, topic_id)


@effects.tool(toolset, touches=frozenset())
async def list_carriers(
    ctx: RunContext[TurnDeps], model: Model | None = None
) -> dict[CarrierBook, list[dict[str, str]]]:
    """List the carriers that cover a model, grouped by book.

    A carrier is a technology or demand the network can carry. Open one with
    `get_carrier` for its levers and boundary ladder.

    Args:
        model: pypsa-eur or pypsa-earth. Defaults to this session's model.
    """
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.carrier_rows(root, model)


@effects.tool(toolset, touches=frozenset())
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
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.carrier_card(root, model, carrier_id, book)


@effects.tool(toolset, touches=frozenset())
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
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.method_card(root, model, method_id)


@effects.tool(toolset, touches=frozenset())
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
    model = _model(ctx.deps, model)
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.data_quality_card(root, model, country)
