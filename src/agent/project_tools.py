"""The project floor both agents share: networks, the workflow clone, files.

A `FunctionToolset` registered on the consultant (`agent.tools`) and on Bob
(`agent.bob`) alike, so the two agents see one definition of each tool.
`list_networks` and `activate_skill` reach only the app's own back channel
and show on every turn (`activate_skill` also opens the playground inside
the turn that calls it, see `agent.playground`); `create_workspace`,
`list_workflow_configs` and
`workspace_status` only queue an app-owned Prefect clone or read a listing
over it, so they need a project but no exec config; `read_file` reads the
checkout and waits for both. Nothing here is held back by the study's
stage: materializing the checkout and reading its files are needed from the
first scoping turn on. The consultant keeps its own study-flavoured tools
(`promote_network`, `attach_figure`, `show_assumptions`) beside this
floor; the Findings tools (`agent.findings_tools`) sit next to it on every
agent with a project.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.knowledge import Model
from agent.playground_text import PLAYGROUND
from agent.skills import PLAYGROUND_SKILL
from agent.toymodel_tools import toy_index_text
from agent.workdir import (
    activate_skill_impl,
    create_workspace_impl,
    list_networks_impl,
    list_workflow_configs_impl,
    monitor_impl,
    query_network_impl,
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
    deps = ctx.deps
    return tool_def if deps.project is not None and deps.halt is None else None


async def workspace_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the checkout-reading tools unless the turn has an exec config
    and a project."""
    deps = ctx.deps
    active = (
        deps.halt is None and deps.exec_config is not None and deps.project is not None
    )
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
async def activate_skill(
    ctx: RunContext[TurnDeps],
    skill: str | None,
    concepts: list[str] | None = None,
    toy_models: list[str] | None = None,
    suggested_topic: str | None = None,
) -> dict[str, Any]:
    """Move the session to a skill: "study" (the guided study), "playground"
    (concepts on toy models) or null (the main mode, the project's own
    networks).

    "study", and leaving the playground for null, ONLY after the user has
    confirmed in so many words, never from a suggestion you made in prose;
    both take effect from the next turn. "playground" is different: open it
    at once when the message is about how something works, a mechanism, a
    term or a small what-if with no reference to the project's networks or
    a study, and answer from the method and toy index it returns, in this
    same turn. When closing the playground pass `concepts` (what was
    covered), `toy_models` (the ids used) and, for the study,
    `suggested_topic` (a topic card slug) so the next agent builds on it.
    """
    result = await activate_skill_impl(
        ctx.deps,
        skill,
        concepts=concepts,
        toy_models=toy_models,
        suggested_topic=suggested_topic,
    )
    if skill == PLAYGROUND_SKILL and "error" not in result:
        # Opening the playground is answered in this same turn: the toy
        # tools read the flag through their prepare hooks, and the method
        # rides back so the model answers the way the playground would.
        ctx.deps.active_skill = PLAYGROUND_SKILL
        result["method"] = PLAYGROUND
        result["toy_index"] = toy_index_text(ctx.deps)
    return result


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
    ctx: RunContext[TurnDeps],
    model: Model | None = None,
    workflow: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone the project's workflow into the project directory to work on.

    Pass `model` (a catalog model id, e.g. pypsa-eur) or `workflow` (a git
    URL), never both; omit both to use the project's pinned workflow, or the
    app's default when the project has no pin yet. The clone runs in the
    background under a monitor that wakes this session when it lands, so
    end your turn after calling it; {"status": "ready"} means the workspace
    already exists. Call this before reading or editing files when the
    checkout is not there yet.
    """
    return await create_workspace_impl(ctx.deps, workflow, ref, model=model)


@project_toolset.tool(prepare=project_present)
async def workspace_status(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Where the project's workflow clone stands.

    Returns {"status": ...} with "pending" while a clone runs, "ready" once the
    checkout exists, "failed" with the reason under "error" when the last clone
    attempt failed, or "absent" when none was requested. Call it to check on a
    clone create_workspace queued, before reading files from the checkout.
    """
    return await workspace_status_impl(ctx.deps)


@project_toolset.tool(prepare=project_present)
async def monitor(
    ctx: RunContext[TurnDeps],
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Watch a run or background task and be woken when it settles.

    Arms a monitor on a run of this project or a task you queued, then halts
    the turn: tell the user what is running and end your reply, the session
    resumes on its own with the outcome. Never poll a status instead.
    `timeout` is seconds, capped by the app.
    """
    return await monitor_impl(ctx.deps, subject_id, timeout)


@project_toolset.tool(prepare=project_present)
async def query_network(
    ctx: RunContext[TurnDeps], network: str, sql: str
) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record.

    Call this before quoting any number from a network in prose: it is the
    same record the report page itself draws from. network is the network's
    id from list_networks.
    """
    return await query_network_impl(ctx.deps, network, sql)


@project_toolset.tool(prepare=workspace_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)
