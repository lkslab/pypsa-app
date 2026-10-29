"""The subagents family: definitions, the registry, `delegate` and the boot check.

`verify_registry` refuses to boot when config and registry disagree, or a subagent
holds a delegating tool.
"""

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, TypeAdapter
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.models import AbstractModel, Model
from pydantic_ai.output import OutputSpec
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import (
    AbstractToolset,
    CombinedToolset,
    FunctionToolset,
    WrapperToolset,
)
from pydantic_ai.usage import RunUsage, UsageLimits

from pypsa_app.backend.agent import effects, family, model, telemetry
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.events import Tag, TreeBudgetExceeded, stream_nodes
from pypsa_app.backend.agent.tree import TREE, Tree, TreeError
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.turn_sink import DelegationEnd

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
class SubagentDeps:
    """What a subagent's tools see: the parent turn's deps.

    A wrapper, so subagent tools cannot slip into the primary's toolset by type.
    """

    turn: TurnDeps


class DelegationFailure(BaseModel):
    """The result a delegation returns when the subagent could not finish."""

    status: Literal["failed"] = "failed"
    reason: str


@dataclass(frozen=True)
class Delegated[OutputT]:
    """A delegation's typed output; `partial` when the budget cut the run short."""

    output: OutputT
    partial: bool = False


@dataclass(frozen=True)
class RegisteredSubagent[OutputT]:
    """One registered subagent: its tree config plus its built agent."""

    name: str
    description: str
    instructions: str
    request_limit: int
    output_type: OutputSpec[OutputT]
    agent: Agent[SubagentDeps, OutputT]
    # The same agent without tools, for the wind-down after a request limit.
    salvage_agent: Agent[SubagentDeps, OutputT]
    # The gates a turn must pass for this subagent to be offered and to hold tools.
    requires: tuple[Gate, ...]

    def available(self, deps: TurnDeps) -> bool:
        """Whether every gate in `requires` passes on this turn."""
        return all(gate(deps) for gate in self.requires)


REGISTRY: dict[str, RegisteredSubagent[Any]] = {}

# Names of tools that start a delegation; no subagent toolset may hold one.
DELEGATING_TOOL_NAMES = frozenset({"delegate"})


def define[OutputT](
    tree: Tree,
    name: str,
    *,
    output_type: OutputSpec[OutputT],
    toolsets: Sequence[AbstractToolset[SubagentDeps]],
    requires: Sequence[Gate] = (),
) -> RegisteredSubagent[OutputT]:
    """Build the spec for the tree's subagent `name`, `TreeError` if absent."""
    config = tree.subagent(name)
    gates = tuple(requires)

    async def gated(ctx: RunContext[SubagentDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return all(gate(ctx.deps.turn) for gate in gates)

    def build(
        held: Sequence[AbstractToolset[SubagentDeps]],
    ) -> Agent[SubagentDeps, OutputT]:
        return Agent(
            name=name,
            deps_type=SubagentDeps,
            output_type=output_type,
            instructions=config.body,
            toolsets=[toolset.filtered(gated) for toolset in held],
        )

    return RegisteredSubagent(
        name=name,
        description=config.description,
        instructions=config.body,
        request_limit=config.request_limit,
        output_type=output_type,
        agent=build(toolsets),
        salvage_agent=build([]),
        requires=gates,
    )


def register(spec: RegisteredSubagent[Any]) -> None:
    """Add `spec` to `REGISTRY`. Raises `ValueError` on a duplicate name."""
    if spec.name in REGISTRY:
        msg = f"subagent {spec.name!r} is already registered"
        raise ValueError(msg)
    REGISTRY[spec.name] = spec


_ANY: TypeAdapter[Any] = TypeAdapter(Any)


def dump_output(output: object) -> Any:
    """A subagent's typed output as JSON-ready data, whichever union member it is."""
    return _ANY.dump_python(output, mode="json")


def _child_model(role: ModelConfig | None, parent: AbstractModel) -> Model:
    """The subagent's own role model, else the parent turn's."""
    if role is not None:
        return model.build_model(role)
    if isinstance(parent, Model):
        return parent
    msg = "the parent turn runs on a model a subagent cannot inherit"
    raise TypeError(msg)


async def run_subagent[OutputT](
    spec: RegisteredSubagent[OutputT],
    brief: str,
    ctx: RunContext[TurnDeps],
) -> Delegated[OutputT] | DelegationFailure:
    """Run `spec`'s agent on `brief`, returning its output or a `DelegationFailure`."""
    if ctx.tool_call_id is None:
        msg = "run_subagent must run inside a tool call"
        raise RuntimeError(msg)
    deps = ctx.deps
    delegation_id = uuid4().hex
    # Naive UTC, matching the row's TIMESTAMP WITHOUT TIME ZONE column.
    started_at = datetime.now(UTC).replace(tzinfo=None)
    tag = Tag(agent=spec.name, parent_id=ctx.tool_call_id)
    child_deps = SubagentDeps(turn=deps)
    usage = RunUsage()
    role = deps.roles.get(f"subagent:{spec.name}")
    result: Delegated[OutputT] | None = None
    failure: DelegationFailure | None = None
    try:
        built = _child_model(role, ctx.model)
        with telemetry.role_span(f"subagent:{spec.name}"):
            async with deps.slots:
                history: list[ModelMessage] | None = None
                try:
                    async with spec.agent.iter(
                        brief,
                        deps=child_deps,
                        model=built,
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
                            model=built,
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
        DelegationEnd(
            call_id=delegation_id,
            agent=spec.name,
            parent_call_id=ctx.tool_call_id,
            input={"brief": brief},
            output=dump_output(result.output) if result is not None else None,
            status="failed" if failure is not None else "succeeded",
            error=failure.reason if failure is not None else None,
            requests=usage.requests,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            started_at=started_at,
        )
    )
    if failure is not None:
        return failure
    assert result is not None  # noqa: S101 failure is set whenever result is not
    return result


def toolset_tool_names(toolset: AbstractToolset[Any]) -> set[str]:
    """Every tool name a `FunctionToolset`, possibly wrapped or combined, holds.

    Raises `TreeError` for any other toolset type, so the depth check is
    never silently blind.
    """
    if isinstance(toolset, FunctionToolset):
        return set(toolset.tools)
    if isinstance(toolset, WrapperToolset):
        return toolset_tool_names(toolset.wrapped)
    if isinstance(toolset, CombinedToolset):
        return set().union(*(toolset_tool_names(t) for t in toolset.toolsets))
    msg = f"cannot enumerate the tools of a {type(toolset).__name__}"
    raise TreeError(msg)


def verify_registry(
    tree: Tree,
    registry: Mapping[str, RegisteredSubagent[Any]],
    delegating: Collection[str],
) -> None:
    """Check the tree's subagents and `registry` agree, and depth stays one.

    Raises `TreeError` when a subagent config has no registered spec, a spec
    has no config, or a spec's toolset holds a tool named in `delegating`.
    """
    in_tree = {spec.name for spec in tree.subagents()}
    in_registry = set(registry)
    if unregistered := sorted(in_tree - in_registry):
        msg = f"subagent config(s) with no registered spec: {unregistered}"
        raise TreeError(msg)
    if unconfigured := sorted(in_registry - in_tree):
        msg = f"registered subagent(s) with no context-tree config: {unconfigured}"
        raise TreeError(msg)
    for name, spec in registry.items():
        held: set[str] = set()
        for toolset in spec.agent.toolsets:
            held |= toolset_tool_names(toolset)
        if clash := sorted(held & set(delegating)):
            msg = f"subagent {name!r} holds delegating tool(s) {clash}"
            raise TreeError(msg)


toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="subagents")


def available(deps: TurnDeps) -> bool:
    """`delegate` shows only while some registered subagent is available."""
    return any(spec.available(deps) for spec in REGISTRY.values())


instructions = family.instructions(toolset, available)


_DELEGATE_DESCRIPTION = (
    "Hand a self-contained job to a specialist subagent that runs inside this "
    "turn and returns a typed result. `brief` is prose: name everything the "
    "specialist needs (ids, paths, what you want back), because it sees nothing "
    "of this conversation. The result carries `partial: true` when the "
    "specialist's request budget cut it short, or "
    '`{"status": "failed", "reason": ...}` on failure; an unknown agent name '
    'returns `{"error": ...}` listing the known agents. Agents:\n'
)


async def _describe(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition:
    """Name the subagents available on this turn in `delegate`'s description."""
    lines = [
        f"- {spec.name}: {spec.description}"
        for config in TREE.subagents()
        if (spec := REGISTRY[config.name]).available(ctx.deps)
    ]
    return replace(tool_def, description=_DELEGATE_DESCRIPTION + "\n".join(lines))


@effects.tool(toolset, touches=frozenset(), prepare=_describe)
async def delegate(ctx: RunContext[TurnDeps], agent: str, brief: str) -> dict[str, Any]:
    """Run the named subagent on `brief`; its description is built by `_describe`."""
    spec = REGISTRY.get(agent)
    if spec is None or not spec.available(ctx.deps):
        known = ", ".join(
            sorted(n for n, s in REGISTRY.items() if s.available(ctx.deps))
        )
        return {"error": f"unknown agent {agent}; known: {known}"}
    result = await run_subagent(spec, brief, ctx)
    if isinstance(result, DelegationFailure):
        return result.model_dump(mode="json")
    output = dump_output(result.output)
    return {**output, "partial": True} if result.partial else output
