"""Subagent definitions, the registry, and its boot-time check against the tree.

`verify_registry` refuses to boot when config and registry disagree, or a subagent
holds a delegating tool.
"""

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.models import AbstractModel, Model
from pydantic_ai.toolsets import (
    AbstractToolset,
    CombinedToolset,
    FunctionToolset,
    WrapperToolset,
)
from pydantic_ai.usage import RunUsage, UsageLimits

from agent import telemetry
from agent.context import ContextError, ContextTree
from agent.deps import TurnDeps
from agent.events import TreeBudgetExceeded, stream_nodes
from agent.llm import build_model
from agent_contract.schemas import ModelConfig

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage

logger = logging.getLogger(__name__)

SALVAGE_PROMPT = (
    "Your request budget is exhausted and you cannot call any more tools. Produce "
    "your final structured output now from what you already found, and state "
    "clearly in it that the investigation was cut short."
)
# The wind-down request plus one output-validation retry.
SALVAGE_REQUEST_LIMIT = 2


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
class Delegated[OutputT: BaseModel]:
    """A delegation's typed output; `partial` when the budget cut the run short."""

    output: OutputT
    partial: bool = False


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
    # The same agent without tools, for the wind-down after a request limit.
    salvage_agent: Agent[SubagentDeps[InputT], OutputT]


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

    def build(
        held: Sequence[AbstractToolset[SubagentDeps[InputT]]],
    ) -> Agent[SubagentDeps[InputT], OutputT]:
        return Agent(
            name=name,
            deps_type=SubagentDeps,
            output_type=output_type,
            instructions=config.body,
            toolsets=list(held),
        )

    return SubagentSpec(
        name=name,
        description=config.description,
        instructions=config.body,
        request_limit=config.request_limit,
        input_type=input_type,
        output_type=output_type,
        agent=build(toolsets),
        salvage_agent=build([]),
    )


def register(spec: SubagentSpec[Any, Any]) -> None:
    """Add `spec` to `REGISTRY`. Raises `ValueError` on a duplicate name."""
    if spec.name in REGISTRY:
        msg = f"subagent {spec.name!r} is already registered"
        raise ValueError(msg)
    REGISTRY[spec.name] = spec


def render_prompt(input: BaseModel) -> str:  # noqa: A002 the brief names the parameter
    """The subagent's prompt: one `field: value` line per field the caller set."""
    return "\n".join(
        f"{field}: {value}"
        for field, value in input.model_dump(exclude_unset=True).items()
    )


def _usage_data(usage: RunUsage) -> dict[str, int]:
    return {
        "requests": usage.requests,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }


def _child_model(role: ModelConfig | None, parent: AbstractModel) -> Model:
    """The subagent's own role model, else the parent turn's."""
    if role is not None:
        return build_model(role)
    if isinstance(parent, Model):
        return parent
    msg = "the parent turn runs on a model a subagent cannot inherit"
    raise TypeError(msg)


async def delegate[InputT: BaseModel, OutputT: BaseModel](
    spec: SubagentSpec[InputT, OutputT],
    input: InputT,  # noqa: A002 the brief names the parameter
    ctx: RunContext[TurnDeps],
) -> Delegated[OutputT] | DelegationFailure:
    """Run `spec`'s agent in-process on `input` and return its typed output.

    Child tool events ride the turn's queue tagged, between `delegation-start` and
    `delegation-end`. When the child hits its own request limit, one tool-less
    request salvages a `partial` output from what it found so far. Every other
    child failure, and a failed salvage, comes back as a `DelegationFailure`.
    """
    if ctx.tool_call_id is None:
        msg = "delegate must run inside a tool call"
        raise RuntimeError(msg)
    deps = ctx.deps
    delegation_id = uuid4().hex
    started_at = datetime.now(UTC).isoformat()
    tag = {"agent": spec.name, "parent_id": ctx.tool_call_id}
    await deps.events.put(
        (
            "delegation-start",
            {"id": delegation_id, **tag, "input": input.model_dump(mode="json")},
        )
    )
    child_deps = SubagentDeps(turn=deps, input=input)
    usage = RunUsage()
    role = deps.roles.get(f"subagent:{spec.name}")
    result: Delegated[OutputT] | None = None
    failure: DelegationFailure | None = None
    try:
        model = _child_model(role, ctx.model)
        with telemetry.role_span(f"subagent:{spec.name}"):
            async with deps.slots:
                history: list[ModelMessage] | None = None
                try:
                    async with spec.agent.iter(
                        render_prompt(input),
                        deps=child_deps,
                        model=model,
                        usage=usage,
                        usage_limits=UsageLimits(request_limit=spec.request_limit),
                    ) as run:
                        async for event in stream_nodes(
                            run, budget=deps.budget, tag=tag
                        ):
                            await deps.events.put(event)
                except TreeBudgetExceeded:
                    raise  # the turn's budget is spent, nothing is left to salvage with
                except UsageLimitExceeded:
                    history = run.all_messages()
                if history is not None:
                    # A fresh usage: the exhausted one would trip the salvage limit.
                    salvage_usage = RunUsage()
                    try:
                        async with spec.salvage_agent.iter(
                            SALVAGE_PROMPT,
                            message_history=history,
                            deps=child_deps,
                            model=model,
                            usage=salvage_usage,
                            usage_limits=UsageLimits(
                                request_limit=SALVAGE_REQUEST_LIMIT
                            ),
                        ) as run:
                            async for event in stream_nodes(
                                run, budget=deps.budget, tag=tag
                            ):
                                await deps.events.put(event)
                    finally:
                        usage.incr(salvage_usage)
                if run.result is None:
                    failure = DelegationFailure(
                        reason="the subagent ended without an output"
                    )
                else:
                    result = Delegated(run.result.output, partial=history is not None)
    except (
        Exception
    ) as e:  # fault isolation; cancellation is a BaseException and propagates
        logger.warning("Subagent failed", extra={"subagent": spec.name}, exc_info=True)
        failure = DelegationFailure(reason=str(e)[:500])
    finally:
        # Tool calls stay parent-only: the parent's tool-call budget is its own.
        ctx.usage.incr(replace(usage, tool_calls=0))
    await deps.events.put(
        (
            "delegation-end",
            {
                "id": delegation_id,
                **tag,
                "input": input.model_dump(mode="json"),
                "started_at": started_at,
                "status": "failed" if failure is not None else "succeeded",
                "partial": result is not None and result.partial,
                "output": result.output.model_dump(mode="json")
                if result is not None
                else None,
                "error": failure.reason if failure is not None else None,
                "usage": _usage_data(usage),
            },
        )
    )
    if failure is not None:
        return failure
    assert result is not None  # noqa: S101 failure is set whenever result is not
    return result


def toolset_tool_names(toolset: AbstractToolset[Any]) -> set[str]:
    """Every tool name a `FunctionToolset`, possibly wrapped or combined, holds.

    Raises `ContextError` for any other toolset type, so the depth check is
    never silently blind.
    """
    if isinstance(toolset, FunctionToolset):
        return set(toolset.tools)
    if isinstance(toolset, WrapperToolset):
        return toolset_tool_names(toolset.wrapped)
    if isinstance(toolset, CombinedToolset):
        return set().union(*(toolset_tool_names(t) for t in toolset.toolsets))
    msg = f"cannot enumerate the tools of a {type(toolset).__name__}"
    raise ContextError(msg)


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
