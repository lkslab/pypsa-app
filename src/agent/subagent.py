"""Run a dev nested agent inside an outer turn's tool call.

A bridge onto main's delegation path (`agent.subagents.delegate`): the run
spends the turn's tree budget per model request, holds a delegation slot,
and frames its tool events between `delegation-start` and `delegation-end`,
so the backend records an `agent_run` row for it. It stays
apart from `delegate` because these agents carry mutable deps and a custom
prompt instead of one typed input.

Failures never raise into the outer tool: a nested run that misbehaves or
hits its request cap comes back as the subagent's failure output.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import FunctionToolCallEvent, FunctionToolResultEvent
from pydantic_ai.usage import RunUsage, UsageLimits

from agent.deps import TurnDeps
from agent.events import tool_call_data, tool_result_data

# Model requests one nested run may make, its own cap inside the tree budget.
DEFAULT_REQUEST_LIMIT = 12


def _usage_data(usage: RunUsage) -> dict[str, int]:
    return {
        "requests": usage.requests,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }


def _dump(output: object) -> Any:
    return output.model_dump(mode="json") if isinstance(output, BaseModel) else None


async def run_nested[DepsT, OutputT](  # noqa: PLR0913 the dispatch's full framing, keyword-only
    nested: Agent[DepsT, OutputT],
    prompt: str,
    *,
    deps: TurnDeps,
    nested_deps: DepsT,
    usage: RunUsage,
    name: str,
    parent_id: str | None,
    on_failure: Callable[[str], OutputT],
    request_limit: int = DEFAULT_REQUEST_LIMIT,
) -> OutputT:
    """Run `nested` for one dispatch and return its typed output.

    `usage` is the outer run's counter, the nested usage is added to it on
    exit without its tool calls. `parent_id` is the outer tool call the
    nested events are parented on. A model that never produces the output
    type, or an exhausted cap, comes back through `on_failure`.
    """
    delegation_id = uuid4().hex
    tag = {"agent": name, "parent_id": parent_id or ""}
    await deps.events.put(
        ("delegation-start", {"id": delegation_id, **tag, "input": {"prompt": prompt}})
    )
    nested_usage = RunUsage()
    error: str | None = None
    output: OutputT
    try:
        async with (
            deps.slots,
            nested.iter(
                prompt,
                deps=nested_deps,
                model=deps.model,
                usage=nested_usage,
                usage_limits=UsageLimits(request_limit=request_limit),
            ) as run,
        ):
            # Model requests run whole, so the nested model needs no
            # streaming support. Only the tool events leave the run.
            async for node in run:
                if Agent.is_model_request_node(node):
                    deps.budget.spend()
                elif Agent.is_call_tools_node(node):
                    async with node.stream(run.ctx) as stream:
                        async for event in stream:
                            if isinstance(event, FunctionToolCallEvent):
                                data = tool_call_data(event.part)
                                await deps.events.put(("tool-call", data | tag))
                            elif isinstance(event, FunctionToolResultEvent):
                                data = tool_result_data(event.part)
                                await deps.events.put(("tool-result", data | tag))
        if run.result is None:  # pragma: no cover, a finished run always has one
            error = "The nested run ended without a result."
            output = on_failure(error)
        else:
            output = run.result.output
    except UsageLimitExceeded as e:
        error = (
            f"The {name} ran out of its {request_limit}-request budget before "
            f"it could answer ({e})."
        )
        output = on_failure(error)
    except UnexpectedModelBehavior as e:
        error = str(e)
        output = on_failure(error)
    finally:
        usage.incr(replace(nested_usage, tool_calls=0))
    await deps.events.put(
        (
            "delegation-end",
            {
                "id": delegation_id,
                **tag,
                "status": "failed" if error is not None else "succeeded",
                "output": _dump(output),
                "error": error,
                "usage": _usage_data(nested_usage),
            },
        )
    )
    return output
