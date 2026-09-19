"""Subagent config vocabulary: grants, deps, envelope, and the config registry.

Pure vocabulary, no I/O and no knowledge of study stages or skills: a
subagent's toolset is derived entirely from its `grants` (later tasks), and
whether it is offered to a turn at all is decided by the caller-supplied
`gate` callable. Nothing here imports `agent.tools`; later tasks build the
scoped file implementations, the generated dispatcher tool, and the
grant-derived toolsets on top of this module.

`DEPTH_CAP` bounds how many subagent calls may nest (a subagent dispatching
another subagent, and so on); `DEFAULT_REQUEST_LIMIT` is the one shared
`UsageLimits(request_limit=...)` value every subagent run gets, with no
per-dispatch override.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from pydantic_ai import RunContext

from agent.deps import TurnDeps

DEFAULT_REQUEST_LIMIT = 25
DEPTH_CAP = 2


# --- grants ------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeGrant:
    filter: str = "all"


@dataclass(frozen=True)
class WorkdirReadGrant:
    """Read access to the project workdir. Empty `prefixes` means all of it."""

    prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkdirWriteGrant:
    """Write access to the project workdir. Empty `prefixes` means all of it."""

    prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShellGrant:
    pass


@dataclass(frozen=True)
class ArtifactsGrant:
    pass


@dataclass(frozen=True)
class FiguresGrant:
    pass


@dataclass(frozen=True)
class DispatchGrant:
    pass


type Grant = (
    KnowledgeGrant
    | WorkdirReadGrant
    | WorkdirWriteGrant
    | ShellGrant
    | ArtifactsGrant
    | FiguresGrant
    | DispatchGrant
)


# --- deps and config -----------------------------------------------------


@dataclass
class SubagentDeps[InputT: BaseModel]:
    """Per-call dependencies threaded through a subagent's own run.

    `state` is the validated input instance, mutable so dynamic instructions
    can cache fetched data onto it across the subagent's own turn.
    """

    turn: TurnDeps
    name: str
    call_id: str | None
    state: InputT


def _always_visible(deps: TurnDeps) -> bool:
    del deps
    return True


@dataclass(frozen=True)
class SubagentConfig[InputT: BaseModel]:
    """A registered subagent: its dispatcher tool name, prompt and grants.

    Generic over its input model only; the output model stays a plain
    `type[BaseModel] | None` field so configs of different output types
    share one registry type. `None` means the subagent replies with plain
    text instead of a structured output.
    """

    name: str
    description: str
    instructions: (
        str | Callable[[RunContext["SubagentDeps[Any]"]], str | Awaitable[str]]
    )
    grants: tuple[Grant, ...]
    input_model: type[InputT]
    output_model: type[BaseModel] | None = None
    request_limit: int = DEFAULT_REQUEST_LIMIT
    gate: Callable[[TurnDeps], bool] = _always_visible


# --- envelope -------------------------------------------------------------


class SubagentEnvelope(BaseModel):
    """The result a dispatch call hands back to the calling turn."""

    output: dict[str, Any] | str | None = None
    error: str | None = None
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


# --- registry --------------------------------------------------------------

_registry: dict[str, SubagentConfig[Any]] = {}


def register(config: SubagentConfig[Any]) -> None:
    """Register a subagent config. Raises ValueError on a duplicate name."""
    if config.name in _registry:
        msg = f"a subagent named '{config.name}' is already registered"
        raise ValueError(msg)
    _registry[config.name] = config


def unregister(name: str) -> None:
    """Remove a subagent config. A no-op when `name` is not registered."""
    _registry.pop(name, None)


def get_config(name: str) -> SubagentConfig[Any] | None:
    """The registered config for `name`, or None when it is not registered."""
    return _registry.get(name)


def registered() -> list[SubagentConfig[Any]]:
    """Every registered subagent config."""
    return list(_registry.values())


# --- prompt rendering --------------------------------------------------------


def render_prompt(state: BaseModel) -> str:
    """The input's set fields as `field: value` lines, one per line.

    Uses `model_dump()`'s field order, restricted to the fields the caller
    actually set (so an unset default never pads out the prompt).
    """
    return "\n".join(
        f"{field}: {value}"
        for field, value in state.model_dump(exclude_unset=True).items()
    )
