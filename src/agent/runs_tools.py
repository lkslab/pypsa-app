"""The `runs` toolset: `diagnose_run` over the diagnostician, and `add_backend`.

Importing it registers the diagnostician and names `diagnose_run` a delegating
tool. `add_backend` registers a cluster from an ssh alias and shows up only in
local mode.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, back_channel, error_result, send
from agent.deps import TurnDeps, json_dict
from agent.diagnostician import DIAGNOSTICIAN, RunInput
from agent.exec_tools import TERMINAL_RUN_STATUSES
from agent.subagents import DELEGATING_TOOL_NAMES, DelegationFailure, delegate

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

    Returns the diagnosis, carrying `partial: true` when the request budget cut
    it short, or `{"status": "failed", "reason": ...}` on failure. A run that has
    not finished is refused.
    """
    try:
        body = json_dict(await send(ctx.deps, "GET", f"/agent/runs/{run_id}"))
    except BackChannelError as e:
        return await error_result(ctx.deps, e)
    if body.get("status") not in TERMINAL_RUN_STATUSES:
        return {
            "error": f"run {run_id} is still {body.get('status')}; "
            "wait for it to finish before diagnosing"
        }
    result = await delegate(DIAGNOSTICIAN, RunInput(run_id=run_id), ctx)
    if isinstance(result, DelegationFailure):
        return result.model_dump(mode="json")
    diagnosis = result.output.model_dump(mode="json")
    return {**diagnosis, "partial": True} if result.partial else diagnosis


async def _local_mode_only(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide `add_backend` unless the turn runs in local mode."""
    return tool_def if ctx.deps.local_mode else None


async def add_backend_impl(
    deps: TurnDeps,
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    """Register `alias` through the app's back channel."""
    return await back_channel(
        deps,
        "POST",
        "/agent/backends",
        json={"alias": alias, "name": name, "remote_root": remote_root},
    )


@runs_toolset.tool(prepare=_local_mode_only)
async def add_backend(
    ctx: RunContext[TurnDeps],
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    """Register a Slurm cluster as a run backend from its ssh alias.

    `alias` must already work as `ssh <alias>` from this machine, with the
    user's own ssh config, key or agent. The app probes ssh and `sinfo`,
    appends the entry to backends.yaml and makes the backend runnable at
    once by `name`, which defaults to the alias.

    Before calling, ask whether the cluster home is quota-limited. When it is,
    pass `remote_root` as a scratch path (absolute or `~/`-rooted); otherwise
    leave it unset. On `{"error": ...}` nothing was written: relay the message,
    and when it mentions host key verification tell the user to run
    `ssh <alias>` once by hand, then retry. When `profile_found` is false,
    show `profile_hint` verbatim as the starter Snakemake profile to create on
    the cluster before the first run; when true, say the profile was found.
    """
    return await add_backend_impl(ctx.deps, alias, name, remote_root)
