"""Subagent config vocabulary, grants, deps, envelope, and the config registry.

Pure vocabulary, no I/O and no knowledge of study stages or skills. A
subagent's toolset is derived entirely from its `grants`, and whether it is
offered to a turn at all is decided by the caller-supplied `gate` callable.
Nothing here imports `agent.tools`, so `tools.py` can import
`dispatch_toolset` from here without a cycle.

`DEPTH_CAP` bounds how many subagent calls may nest, a subagent dispatching
another subagent, and so on. `DEFAULT_REQUEST_LIMIT` is the shared
`UsageLimits(request_limit=...)` value every subagent run gets, with no
per-dispatch override.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, assert_never

import httpx
from pydantic import BaseModel
from pydantic_ai import RunContext, Tool
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

from agent.deps import TurnDeps, back_channel_error, halt_turn, headers, json_dict

DEFAULT_REQUEST_LIMIT = 25
DEPTH_CAP = 2


# --- grants ------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeGrant:
    filter: str = "all"


def _validate_prefixes(prefixes: tuple[str, ...]) -> None:
    """Reject a prefix that is empty once trailing slashes are stripped.

    `("",)` or `("/",)` would rstrip to `""`, matching no relative path in
    `tools._check_scope` and so denying every call while `unrestricted` stays
    reserved for the empty tuple. Failing at grant construction catches the
    mis-spelling before it reaches a per-call refusal.
    """
    for prefix in prefixes:
        if not prefix.rstrip("/"):
            msg = (
                f"grant prefix {prefix!r} is empty once trailing slashes are "
                "stripped; use an empty tuple for unrestricted access"
            )
            raise ValueError(msg)


@dataclass(frozen=True)
class WorkdirReadGrant:
    """Read access to the project workdir. Empty `prefixes` means all of it."""

    prefixes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_prefixes(self.prefixes)


@dataclass(frozen=True)
class WorkdirWriteGrant:
    """Write access to the project workdir. Empty `prefixes` means all of it."""

    prefixes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_prefixes(self.prefixes)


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


def grant_satisfied(grant: Grant, deps: TurnDeps) -> bool:
    """Whether `grant`'s capability is actually available this turn.

    A markdown subagent's visibility gate is the conjunction of this check
    over its own grants. A knowledge grant needs `deps.knowledge`, the
    workdir/artifacts/figures grants need `deps.project`, a shell grant needs
    both `deps.project` and `deps.exec_config`, and a dispatch grant is always
    satisfied since the dispatch toolset itself degrades to no peers rather
    than refusing. The `match` is exhaustive over `Grant`, so a new grant kind
    fails mypy here instead of silently falling through to some other kind's
    rule.
    """
    match grant:
        case KnowledgeGrant():
            return deps.knowledge is not None
        case ShellGrant():
            return deps.project is not None and deps.exec_config is not None
        case DispatchGrant():
            return True
        case (
            WorkdirReadGrant() | WorkdirWriteGrant() | ArtifactsGrant() | FiguresGrant()
        ):
            return deps.project is not None
        case _:
            assert_never(grant)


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
    """A registered subagent, its dispatcher tool name, prompt and grants.

    Generic over its input model only. The output model stays a plain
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


class TaskInput(BaseModel):
    """The input model for a markdown subagent, one free-text task."""

    task: str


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
    """Register a subagent config. Raises ValueError on a duplicate name.

    Also mounts the config's generated dispatcher tool onto `dispatch_toolset`
    (the consultant-side accessor, `lambda deps: deps`, since a consultant's
    own deps are already `TurnDeps`) and onto `subagent_dispatch_toolset` (the
    accessor a subagent's own run uses, `lambda deps: deps.turn`), so both
    stay in sync with the registry as it changes.

    Both `Tool` objects are built before anything is mutated, so a failure
    building either one (e.g. `input_model.model_json_schema()` on an exotic
    model) leaves the registry and both toolsets untouched instead of
    half-registered.
    """
    if config.name in _registry:
        msg = f"a subagent named '{config.name}' is already registered"
        raise ValueError(msg)
    consultant_tool = dispatcher_tool(config, lambda deps: deps)
    subagent_tool = dispatcher_tool(config, lambda deps: deps.turn)
    _registry[config.name] = config
    _dispatch_functions.add_tool(consultant_tool)
    _subagent_dispatch_functions.add_tool(subagent_tool)


def unregister(name: str) -> None:
    """Remove a subagent config. A no-op when `name` is not registered."""
    _registry.pop(name, None)
    _dispatch_functions.tools.pop(name, None)
    _subagent_dispatch_functions.tools.pop(name, None)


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


# --- dispatcher tool ---------------------------------------------------------

_DISPATCH_ROUTE = "/api/v1/agent/subagents"


def dispatcher_tool(
    config: SubagentConfig[Any], to_turn_deps: Callable[[Any], TurnDeps]
) -> Tool[Any]:
    """Build `config`'s dispatcher tool, its schema generated from `input_model`.

    `to_turn_deps` maps whatever deps type the calling agent carries onto the
    `TurnDeps` the back channel needs. The consultant passes its deps through
    unchanged (`lambda deps: deps`), a subagent's own run instead reaches
    through `SubagentDeps.turn`.

    On a 2xx response returns the body verbatim and calls `halt_turn`, so the
    model gets exactly one more request (tools stripped) to report and end
    the turn, the same poll-prevention rule every other dispatching tool
    uses. An `httpx.HTTPError` or a non-2xx response returns `{"error": ...}`
    without halting.
    """

    async def dispatch(ctx: RunContext[Any], **kwargs: Any) -> dict[str, Any]:
        deps = to_turn_deps(ctx.deps)
        state = config.input_model.model_validate(kwargs)
        try:
            response = await deps.http.post(
                f"{deps.app_base_url}{_DISPATCH_ROUTE}",
                headers=headers(deps),
                json={
                    "name": config.name,
                    "input": state.model_dump(mode="json"),
                    "call_id": ctx.tool_call_id,
                },
            )
        except httpx.HTTPError as e:
            return {"error": f"Could not dispatch {config.name}: {e}"}
        if not response.is_success:
            return {"error": back_channel_error(response)}
        body = json_dict(response)
        halt_turn(deps, f"monitor {body['monitor_id']} armed on subagent {config.name}")
        return body

    return Tool.from_schema(
        function=dispatch,
        name=config.name,
        description=config.description,
        json_schema=config.input_model.model_json_schema(),
        takes_ctx=True,
    )


# The consultant-side function toolset `register`/`unregister` keep in sync
# with the config registry, one dispatcher tool per registered config.
_dispatch_functions: FunctionToolset[TurnDeps] = FunctionToolset()


async def _dispatch_gate(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """Hide a dispatcher tool once its config's gate rejects the turn's deps.

    Looked up by name and evaluated per request, never cached at registration
    time, so a gate reading e.g. the active skill reflects the turn it runs in.
    """
    config = get_config(tool_def.name)
    return config is not None and config.gate(ctx.deps)


dispatch_toolset: AbstractToolset[TurnDeps] = _dispatch_functions.filtered(
    _dispatch_gate
)


# The subagent-side twin of `_dispatch_functions`/`dispatch_toolset`, keyed
# off `deps.turn` since a subagent's own run carries `SubagentDeps`. Live, so
# a peer registered or unregistered after an Agent is built is still picked up.
_subagent_dispatch_functions: FunctionToolset[SubagentDeps[Any]] = FunctionToolset()


async def _subagent_dispatch_gate(
    ctx: RunContext[SubagentDeps[Any]], tool_def: ToolDefinition
) -> bool:
    """Hide a dispatcher tool once its config's gate rejects the calling turn.

    Mirrors `_dispatch_gate`, reading the turn off `ctx.deps.turn`
    (`SubagentDeps.turn`) instead of `ctx.deps` directly.
    """
    config = get_config(tool_def.name)
    return config is not None and config.gate(ctx.deps.turn)


subagent_dispatch_toolset: AbstractToolset[SubagentDeps[Any]] = (
    _subagent_dispatch_functions.filtered(_subagent_dispatch_gate)
)
