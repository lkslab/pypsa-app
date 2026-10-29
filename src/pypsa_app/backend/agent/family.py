"""The shared builder of a family's `instructions` callable."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.tree import TREE


def instructions(
    toolset: FunctionToolset[Any], available: Gate
) -> Callable[[RunContext[TurnDeps]], str | None]:
    """The family's instruction callable, gated like its tools.

    Returns the family's text while `available` holds for the turn, else its
    off text, which is `None` for every family without one.
    """
    family_id = toolset.id
    assert family_id is not None  # noqa: S101 - every family toolset has an id

    def render(ctx: RunContext[TurnDeps]) -> str | None:
        if available(ctx.deps):
            return TREE.family(family_id)
        return TREE.family_off(family_id)

    return render
