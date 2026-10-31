"""The shared builder of a family's `instructions` callable."""

import string
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import KnowledgeError
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.tree import TREE, TreeError


def instructions(
    toolset: FunctionToolset[Any], available: Gate, **values: str
) -> Callable[[RunContext[TurnDeps]], str | None]:
    """The family's instruction callable, gated like its tools.

    Returns the family's text while `available` holds for the turn, else its
    off text, which is `None` for every family without one. With `values`,
    the family text's `$placeholder`s are substituted, and a placeholder
    without a value raises `TreeError`.
    """
    family_id = toolset.id
    assert family_id is not None  # noqa: S101 - every family toolset has an id

    text = TREE.family(family_id)
    if values:
        try:
            text = string.Template(text).substitute(values)
        except KeyError as exc:
            msg = f"family {family_id!r} is missing a value for {exc}"
            raise TreeError(msg) from exc

    def render(ctx: RunContext[TurnDeps]) -> str | None:
        if available(ctx.deps):
            return text
        return TREE.family_off(family_id)

    return render


@contextmanager
def model_facing() -> Iterator[None]:
    """Turn a `KnowledgeError` into a `ModelRetry` carrying its model-facing message."""
    try:
        yield
    except KnowledgeError as e:
        raise ModelRetry(str(e)) from e
