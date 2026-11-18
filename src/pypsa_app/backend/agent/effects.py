"""Tool effects declared at registration, read back from tool metadata."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, get_args

from pydantic_ai.tools import ToolDefinition, ToolPrepareFunc
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.schemas.agent import ChartPart, ChartRefPart, ReportRefPart
from pypsa_app.backend.schemas.session_events import Resource

type Part = type[ChartPart | ChartRefPart | ReportRefPart]


def _kind(model: Part) -> str:
    (kind,) = get_args(model.model_fields["type"].annotation)
    return str(kind)


_PARTS: dict[str, Part] = {
    _kind(m): m for m in (ChartPart, ChartRefPart, ReportRefPart)
}


@dataclass(frozen=True)
class Effects:
    """What a tool's result does to the UI: resources touched and a chip part."""

    touches: tuple[Resource, ...]
    part: Part | None


def tool[F: Callable[..., Any]](
    toolset: FunctionToolset[Any],
    *,
    touches: frozenset[Resource],
    part: Part | None = None,
    name: str | None = None,
    prepare: ToolPrepareFunc[Any] | None = None,
) -> Callable[[F], F]:
    """Register a function on `toolset`, declaring its effects into tool metadata."""

    def register(fn: F) -> F:
        kwargs: dict[str, Any] = {}
        if name is not None:
            kwargs["name"] = name
        if prepare is not None:
            kwargs["prepare"] = prepare
        toolset.add_function(
            fn,
            **kwargs,
            metadata={
                "touches": sorted(touches),
                "part": None if part is None else _kind(part),
            },
        )
        return fn

    return register


def of(tool_def: ToolDefinition) -> Effects:
    """The effects declared on a tool definition, `RuntimeError` if it has none."""
    metadata = tool_def.metadata
    if metadata is None or "touches" not in metadata:
        msg = f"tool {tool_def.name!r} declares no effects"
        raise RuntimeError(msg)
    kind = metadata.get("part")
    return Effects(tuple(metadata["touches"]), None if kind is None else _PARTS[kind])
