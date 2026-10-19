"""The `runs` toolset: `diagnose_run` over the diagnostician, plus the live-run
tools `get_run_status` and `cancel_run`.

Importing it registers the diagnostician; `DIAGNOSE_TOOL_NAME` names
`diagnose_run` a delegating tool for `verify_registry`. `add_backend` lives on
the project floor (`agent.project_tools`), not here: registering a cluster
must not wait for the study skill.
"""

from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.diagnostician import DIAGNOSTICIAN
from pypsa_app.backend.agent.exec_tools import (
    TERMINAL_RUN_STATUSES,
    cancel_run_impl,
    get_run_status_impl,
)
from pypsa_app.backend.agent.subagents import (
    DelegationFailure,
    dump_output,
    run_subagent,
)
from pypsa_app.backend.services.agent import turn_actions

DIAGNOSE_TOOL_NAME = "diagnose_run"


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


@effects.tool(runs_toolset, touches=frozenset(), prepare=_diagnose_enabled)
async def diagnose_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Diagnose a failed run: its cause, evidence and a dry-run-checked config fix.

    Returns the diagnosis, carrying `partial: true` when the request budget cut
    it short, or `{"status": "failed", "reason": ...}` on failure. A run that has
    not finished is refused.
    """
    deps = ctx.deps
    try:
        view = await calls.call(
            deps,
            lambda db, access: turn_actions.session_run_view(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
                log_lines=0,
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = view.model_dump(mode="json")
    if body.get("status") not in TERMINAL_RUN_STATUSES:
        return {
            "error": f"run {run_id} is still {body.get('status')}; "
            "wait for it to finish before diagnosing"
        }
    result = await run_subagent(DIAGNOSTICIAN, f"Diagnose run {run_id}.", ctx)
    if isinstance(result, DelegationFailure):
        return result.model_dump(mode="json")
    diagnosis = dump_output(result.output)
    return {**diagnosis, "partial": True} if result.partial else diagnosis


@effects.tool(runs_toolset, touches=frozenset(), prepare=_diagnose_enabled)
async def get_run_status(
    ctx: RunContext[TurnDeps],
    run_id: str,
    log_lines: Annotated[int, Field(ge=0, le=200)] = 0,
) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id.

    A failed run lists every failed job's exception and traceback. A live run
    also lists its running and recent jobs. `log_lines` (0-200) adds the
    console tail. A watched live run allows one read per turn.
    """
    return await get_run_status_impl(ctx.deps, run_id, log_lines=log_lines)


@effects.tool(runs_toolset, touches=frozenset(), prepare=_diagnose_enabled)
async def cancel_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Cancel a run you started in this session by its id.

    Refused for a run the user or another session started. A run that already
    finished answers `cancelled: false` with its status.
    """
    return await cancel_run_impl(ctx.deps, run_id)
