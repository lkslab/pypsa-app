"""Tool effects declared at registration.

Every agent tool registers through `tool`, stating the resources a call can
change. The turn stream carries them on `tool-result` so the frontend stales
the matching caches. `tools.py` runs `verify_touches` at import, so a tool
registered without a declaration fails at startup.
"""

from collections.abc import Callable, Collection
from typing import Any

from pydantic_ai.tools import ToolPrepareFunc
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.schemas.turn_events import Resource

TOUCHES: dict[str, frozenset[Resource]] = {}
_REGISTERED: set[tuple[int, str]] = set()


def tool[F: Callable[..., Any]](
    toolset: FunctionToolset[Any],
    *,
    touches: frozenset[Resource],
    name: str | None = None,
    prepare: ToolPrepareFunc[Any] | None = None,
    description: str | None = None,
) -> Callable[[F], F]:
    """Register a function on `toolset`, recording the resources it touches.

    A name registered twice on one toolset raises. The same name on another
    toolset (the diagnostician reuses the primary's exec tools) must declare
    the same resources, since the table is keyed by name.
    """

    def register(fn: F) -> F:
        tool_name = name or fn.__name__
        key = (id(toolset), tool_name)
        if key in _REGISTERED:
            msg = f"tool {tool_name!r} is registered twice on one toolset"
            raise RuntimeError(msg)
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
        toolset.add_function(fn, **kwargs)
        _REGISTERED.add(key)
        TOUCHES[tool_name] = touches
        return fn

    return register


def touched(tool_name: str) -> list[Resource]:
    """The resources a tool touches, sorted; `KeyError` for an unregistered name."""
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
