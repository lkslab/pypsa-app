"""The `runs` toolset: `diagnose_run`, the model-facing wrapper over the diagnostician.

Visible only while the turn could actually diagnose: an exec config, a project
and a cloned-workflow url. Importing this module registers the diagnostician
and names `diagnose_run` a delegating tool, so `agent.tools`' boot-time
`verify_registry` sees both.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.diagnostician import DIAGNOSTICIAN, RunInput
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

    Runs a specialist inside this turn and returns its diagnosis, or a
    `{"status": "failed", "reason": ...}` when it could not finish.
    """
    result = await delegate(DIAGNOSTICIAN, RunInput(run_id=run_id), ctx)
    return result.model_dump(mode="json")
