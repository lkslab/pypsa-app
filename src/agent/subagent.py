"""Run a nested agent inside an outer turn's tool call.

Every subagent (the plotter, and the specialists that follow it) runs the
same way: on the outer turn's model, against the outer turn's usage counter
so its tokens bill to the turn, capped in requests so a looping subagent
cannot spend the whole turn budget, and with every tool call it makes
forwarded into the outer turn's event queue tagged with the subagent's name
and the outer call that dispatched it. The outer loop merges that queue into
its stream (`loop._merge`), so nested calls reach the chat and the Context
tab live, while the nested transcript itself never enters the outer model's
history.

Failures never raise into the outer tool: a nested run that misbehaves or
hits its request cap comes back as the subagent's failure output, which the
outer model reads like any other tool result. No outer tool may hold the
executor's per-workdir lock around a nested run, or a nested shell call
would wait on it forever.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import (
    AgentStreamEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
)
from pydantic_ai.usage import RunUsage, UsageLimits

from agent.deps import TurnDeps
from agent.events import TurnEvent, tool_call_data, tool_result_data

# Model requests one nested run may make on top of the turn's count so far.
DEFAULT_REQUEST_LIMIT = 12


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

    `usage` is the outer run's counter, shared so the nested tokens count as
    part of the turn; the request cap is therefore set relative to the count
    at entry. `parent_id` is the outer tool call that dispatched this run,
    the id nested events are parented on. A model that never produces the
    output type, or an exhausted cap, comes back through `on_failure`. The
    dispatching tool guards `deps.model` itself: a test overrides the nested
    agent's model and passes none.

    Only the call-tools nodes are streamed, for their tool events; model
    requests run whole, so the nested model needs no streaming support and
    its text never leaves the run.
    """
    limits = UsageLimits(request_limit=usage.requests + request_limit)
    tag = {"agent": name, "parent_id": parent_id}
    try:
        async with nested.iter(
            prompt,
            deps=nested_deps,
            model=deps.model,
            usage=usage,
            usage_limits=limits,
        ) as run:
            async for node in run:
                if deps.events is None or not Agent.is_call_tools_node(node):
                    continue
                async with node.stream(run.ctx) as stream:
                    async for event in stream:
                        await _forward(deps.events, event, tag)
    except (UnexpectedModelBehavior, UsageLimitExceeded) as e:
        return on_failure(str(e))
    if run.result is None:  # pragma: no cover, a finished run always has one
        return on_failure("The nested run ended without a result.")
    return run.result.output


async def _forward(
    queue: asyncio.Queue[TurnEvent], event: AgentStreamEvent, tag: dict[str, Any]
) -> None:
    """Push one nested tool event onto the outer turn's queue, tagged."""
    if isinstance(event, FunctionToolCallEvent):
        await queue.put(("tool-call", tool_call_data(event.part) | tag))
    elif isinstance(event, FunctionToolResultEvent):
        await queue.put(("tool-result", tool_result_data(event.part) | tag))
