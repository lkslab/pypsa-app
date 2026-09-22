"""The project floor both agents share: networks, the workflow clone, files.

A `FunctionToolset` registered on the consultant (`agent.tools`) and on Bob
(`agent.bob`) alike, so the two agents see one definition of each tool.
`list_networks` and `activate_skill` reach only the app's own back channel
and show on every turn; `create_workspace`, `list_workflow_configs` and
`workspace_status` only queue an app-owned Prefect clone or read a listing
over it, so they need a project but no exec config; `read_file` reads the
checkout and waits for both. Nothing here is held back by the study's
stage: materializing the checkout and reading its files are needed from the
first scoping turn on. The consultant keeps its own study-flavoured tools
(`save_report`, `promote_network`, `attach_figure`, `show_assumptions`)
beside this floor.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.workdir import (
    activate_skill_impl,
    create_workspace_impl,
    list_networks_impl,
    list_workflow_configs_impl,
    read_file_impl,
    workspace_status_impl,
)

project_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide a tool unless the turn has a project.

    The clone, config-listing and status tools only reach the app's own back
    channel (a queued Prefect git clone, a listing over it), so none needs
    an exec config to be safe to expose.
    """
    return tool_def if ctx.deps.project is not None else None


async def workspace_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the checkout-reading tools unless the turn has an exec config
    and a project."""
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
    return tool_def if active else None


@project_toolset.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the project's energy system networks.

    Each entry carries the network's id and name, whether it is solved (holds
    optimisation results), the run that produced it when a study run did,
    its snapshots (count, start, end, frequency), its bus carriers and the
    countries it covers.
    """
    return await list_networks_impl(ctx.deps)


@project_toolset.tool
async def activate_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, Any]:
    """Turn on a guided skill (e.g. "study") for the rest of the session.

    Call this ONLY after the user has confirmed they want the guided study,
    never on your own initiative from a suggestion you made in prose. It
    takes effect starting the next turn.
    """
    return await activate_skill_impl(ctx.deps, skill)


@project_toolset.tool(prepare=project_present)
async def list_workflow_configs(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow.

    Reads the actual clone, so this is what to use to find a real configfile
    (e.g. config/test/config.validator.yaml) and to answer "what can I run
    here".
    """
    return await list_workflow_configs_impl(ctx.deps)


@project_toolset.tool(prepare=project_present)
async def create_workspace(
    ctx: RunContext[TurnDeps], workflow: str | None = None, ref: str | None = None
) -> dict[str, Any]:
    """Clone the project's workflow into the project directory to work on.

    Omit workflow to use the project's pinned one, or the app's default
    workflow when the project has no pin yet. Returns {"status": "pending"}
    while the clone runs in the background, or {"status": "ready"} when the
    workspace already exists. Call this before reading or editing files when the
    checkout is not there yet.
    """
    return await create_workspace_impl(ctx.deps, workflow, ref)


@project_toolset.tool(prepare=project_present)
async def workspace_status(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Where the project's workflow clone stands.

    Returns {"status": ...} with "pending" while a clone runs, "ready" once the
    checkout exists, "failed" with the reason under "error" when the last clone
    attempt failed, or "absent" when none was requested. Call it to check on a
    clone create_workspace queued, before reading files from the checkout.
    """
    return await workspace_status_impl(ctx.deps)


@project_toolset.tool(prepare=workspace_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)
