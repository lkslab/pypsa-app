"""Run a dev nested agent inside an outer turn's tool call.

A bridge onto main's delegation path (`agent.subagents.delegate`): the run
spends the turn's tree budget per model request, holds a delegation slot,
tags its tool calls with its name and the outer call, and closes with a
`DelegationEnd`, so the sink records an `agent_run` row for it. It stays
apart from `delegate` because these agents carry mutable deps and a custom
prompt instead of one typed input.

Failures never raise into the outer tool: a nested run that misbehaves or
hits its request cap comes back as the subagent's failure output.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.usage import RunUsage, UsageLimits

from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import Tag, tool_events
from pypsa_app.backend.services.agent.turn_sink import DelegationEnd

# Model requests one nested run may make, its own cap inside the tree budget.
DEFAULT_REQUEST_LIMIT = 12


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
    # Naive UTC, matching the row's TIMESTAMP WITHOUT TIME ZONE column.
    started_at = datetime.now(UTC).replace(tzinfo=None)
    tag = Tag(agent=name, parent_id=parent_id or "")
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
                            for item in tool_events(event, tag):
                                await deps.events.put(item)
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
        DelegationEnd(
            call_id=delegation_id,
            agent=name,
            parent_call_id=tag.parent_id,
            input={"prompt": prompt},
            output=_dump(output),
            status="failed" if error is not None else "succeeded",
            error=error,
            requests=nested_usage.requests,
            input_tokens=nested_usage.input_tokens,
            output_tokens=nested_usage.output_tokens,
            cache_read_tokens=nested_usage.cache_read_tokens,
            cache_write_tokens=nested_usage.cache_write_tokens,
            started_at=started_at,
        )
    )
    return output
