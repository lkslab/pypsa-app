"""Subagent definitions, the registry, and its boot-time check against the tree.

A subagent's prose lives in `agents/<name>.md` (mode `subagent`); its code side,
the input and output models and the toolsets it may call, is built here by
`define` and kept in `REGISTRY`. `verify_registry` refuses to boot when the two
sides disagree, or when a subagent holds a delegating tool (depth stays one).
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, WrapperToolset

from agent.context import ContextError, ContextTree
from agent.deps import TurnDeps


@dataclass
class SubagentDeps[InputT: BaseModel]:
    """What a subagent's tools see: the parent turn's deps plus its own input."""

    turn: TurnDeps
    input: InputT


class DelegationFailure(BaseModel):
    """The result a delegation returns when the subagent could not finish."""

    status: Literal["failed"] = "failed"
    reason: str


@dataclass(frozen=True)
class SubagentSpec[InputT: BaseModel, OutputT: BaseModel]:
    """One registered subagent: its tree config plus its built agent."""

    name: str
    description: str
    instructions: str
    request_limit: int
    input_type: type[InputT]
    output_type: type[OutputT]
    agent: Agent[SubagentDeps[InputT], OutputT]


REGISTRY: dict[str, SubagentSpec[Any, Any]] = {}

# Names of tools that start a delegation; no subagent toolset may hold one.
DELEGATING_TOOL_NAMES: set[str] = set()


def define[InputT: BaseModel, OutputT: BaseModel](
    tree: ContextTree,
    name: str,
    *,
    input_type: type[InputT],
    output_type: type[OutputT],
    toolsets: Sequence[AbstractToolset[SubagentDeps[InputT]]],
) -> SubagentSpec[InputT, OutputT]:
    """Build the spec for the tree's subagent `name`.

    Raises `ContextError` when the tree has no such subagent.
    """
    config = tree.subagent(name)
    agent: Agent[SubagentDeps[InputT], OutputT] = Agent(
        name=name,
        deps_type=SubagentDeps,
        output_type=output_type,
        instructions=config.body,
        toolsets=list(toolsets),
    )
    return SubagentSpec(
        name=name,
        description=config.description,
        instructions=config.body,
        request_limit=config.request_limit,
        input_type=input_type,
        output_type=output_type,
        agent=agent,
    )


def register(spec: SubagentSpec[Any, Any]) -> None:
    """Add `spec` to `REGISTRY`. Raises `ValueError` on a duplicate name."""
    if spec.name in REGISTRY:
        msg = f"subagent {spec.name!r} is already registered"
        raise ValueError(msg)
    REGISTRY[spec.name] = spec


def toolset_tool_names(toolset: AbstractToolset[Any]) -> set[str]:
    """Every tool name a `FunctionToolset`, possibly wrapped, actually holds.

    Unwraps a `WrapperToolset` chain down to the underlying `FunctionToolset`.
    """
    if isinstance(toolset, FunctionToolset):
        return set(toolset.tools)
    if isinstance(toolset, WrapperToolset):
        return toolset_tool_names(toolset.wrapped)
    return set()


def verify_registry(
    tree: ContextTree,
    registry: Mapping[str, SubagentSpec[Any, Any]],
    delegating: Collection[str],
) -> None:
    """Check the tree's subagents and `registry` agree, and depth stays one.

    Raises `ContextError` when a subagent config has no registered spec, a spec
    has no config, or a spec's toolset holds a tool named in `delegating`.
    """
    in_tree = {spec.name for spec in tree.subagents()}
    in_registry = set(registry)
    if unregistered := sorted(in_tree - in_registry):
        msg = f"subagent config(s) with no registered spec: {unregistered}"
        raise ContextError(msg)
    if unconfigured := sorted(in_registry - in_tree):
        msg = f"registered subagent(s) with no context-tree config: {unconfigured}"
        raise ContextError(msg)
    for name, spec in registry.items():
        held: set[str] = set()
        for toolset in spec.agent.toolsets:
            held |= toolset_tool_names(toolset)
        if clash := sorted(held & set(delegating)):
            msg = f"subagent {name!r} holds delegating tool(s) {clash}"
            raise ContextError(msg)
