"""The `runs` toolset: `diagnose_run`, the model-facing wrapper over the diagnostician.

Importing it registers the diagnostician and names `diagnose_run` a delegating tool.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, error_result, send
from agent.deps import TurnDeps, json_dict
from agent.diagnostician import DIAGNOSTICIAN, RunInput
from agent.exec_tools import TERMINAL_RUN_STATUSES
from agent.subagents import DELEGATING_TOOL_NAMES, delegate

DELEGATING_TOOL_NAMES.add("diagnose_run")


async def _diagnose_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide `diagnose_run` unless the turn has exec, a project and a workflow."""
    deps = ctx.deps
    active = (
        deps.exec_config is not None
        and deps.project is not None
        and bool(deps.project.workflow_url)
    )
    return tool_def if active else None


runs_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


@runs_toolset.tool(prepare=_diagnose_enabled)
async def diagnose_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Diagnose a failed run: its cause, evidence and a dry-run-checked config fix.

    Returns the diagnosis, or `{"status": "failed", "reason": ...}` on failure.
    A run that has not finished is refused.
    """
    try:
        body = json_dict(await send(ctx.deps, "GET", f"/runs/{run_id}"))
    except BackChannelError as e:
        return await error_result(ctx.deps, e)
    if body.get("status") not in TERMINAL_RUN_STATUSES:
        return {
            "error": f"run {run_id} is still {body.get('status')}; "
            "wait for it to finish before diagnosing"
        }
    result = await delegate(DIAGNOSTICIAN, RunInput(run_id=run_id), ctx)
    return result.model_dump(mode="json")
