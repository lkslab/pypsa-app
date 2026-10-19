"""Tool effects declared at registration, carried on each `tool-result`."""

from collections.abc import Callable, Collection
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.tools import ToolPrepareFunc
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.schemas.turn_events import Resource

TOUCHES: dict[str, frozenset[Resource]] = {}


def tool[F: Callable[..., Any]](
    toolset: FunctionToolset[Any] | Agent[Any, Any],
    *,
    touches: frozenset[Resource],
    name: str | None = None,
    prepare: ToolPrepareFunc[Any] | None = None,
    description: str | None = None,
    retries: int | None = None,
) -> Callable[[F], F]:
    """Register a function on `toolset`, recording the resources it touches.

    `toolset` may also be a nested agent, whose own function toolset takes
    the tool (`Agent.tool`).
    """

    def register(fn: F) -> F:
        tool_name = name or fn.__name__
        if TOUCHES.get(tool_name, touches) != touches:
            msg = (
                f"tool {tool_name!r} declares other effects than its first registration"
            )
            raise RuntimeError(msg)
        kwargs: dict[str, Any] = {}
        if name is not None:
            kwargs["name"] = name
        if prepare is not None:
            kwargs["prepare"] = prepare
        if description is not None:
            kwargs["description"] = description
        if retries is not None:
            kwargs["retries"] = retries
        if isinstance(toolset, Agent):
            toolset.tool(**kwargs)(fn)
        else:
            toolset.add_function(fn, **kwargs)
        TOUCHES[tool_name] = touches
        return fn

    return register


def touched(tool_name: str) -> list[Resource]:
    """The resources a tool touches, sorted, `KeyError` if unregistered."""
    return sorted(TOUCHES[tool_name])


def verify_touches(tool_names: Collection[str]) -> None:
    """Raise unless `tool_names` is exactly the set of declared tools."""
    names = set(tool_names)
    missing = sorted(names - TOUCHES.keys())
    extra = sorted(TOUCHES.keys() - names)
    if missing or extra:
        msg = (
            f"tool effects out of step with toolsets: missing {missing}, extra {extra}"
        )
        raise RuntimeError(msg)
