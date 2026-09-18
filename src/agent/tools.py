"""The assistant agent and its tools.

Most tools call the pypsa-app API or dispatch a nested agent. The workspace
tools reach the session's project directory through `agent.workdir` and
are hidden unless the turn carries both an exec config and a project; the
two that hand a run's outputs to the app wait for post-oracle.
create_workspace is the exception, since it only queues an app-owned Prefect
git clone, not unsandboxed exec, so it is hidden only for lack of a project.
`save_report` shows only without a project; a project's report is report.md.
"""

import logging
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.artifact_tools import artifact_toolset
from agent.assumptions_planner import show_assumptions_planned
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.deps import TurnDeps, json_dict, json_list
from agent.deps import headers as _headers
from agent.interview import (
    CONSULTANT,
    chat_instructions,
    project_instructions_text,
    study_instructions,
)
from agent.report_tools import report_toolset
from agent.run_tools import run_toolset
from agent.runner_tools import runner_toolset
from agent.scope_tools import scope_toolset
from agent.skills import skill_descriptions
from agent.workdir import (
    _project_dir_path,
    activate_skill_impl,
    attach_figure_impl,
    create_workspace_impl,
    list_workflow_configs_impl,
    promote_network_impl,
    read_file_impl,
    workspace_status_impl,
)

logger = logging.getLogger(__name__)

INSTRUCTIONS = CONSULTANT + "\nSkills the user can activate:\n" + skill_descriptions()

_EXEC_WORKFLOW_GUIDANCE = """\
Check `git status` and `git diff` first, the tree may carry edits from
earlier turns. A full workflow runs through the `snakemake` tool (dry-run
with execute=False, then execute=True to dispatch) or, for a one-off run of
a chosen config, the `run_config` tool; never the shell, where it is
rejected and would time out anyway. A dispatched run finishes later and the
conversation resumes automatically when it does, so never wait or poll for
it. After a failed run, diagnose
it, then prepare and dry-run-validate a fix, and wait for the user's
confirmation before redispatching. Once a run has solved a network,
`promote_network` turns its output file (.nc, .h5 or .xlsx) into a saved
network in the app. `attach_figure` shows a figure file from the project
directory in the chat: a `.json` file is a chart following the figure
guide below, a `.png`, `.svg` or `.html` file is shown as a static file.
"""


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        scope_toolset,
        run_toolset,
        artifact_toolset,
        bundle_toolset,
        runner_toolset,
        check_toolset,
        report_toolset,
    ],
)


@agent.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return json_list(response)


async def _chat_only(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide `save_report` in a project session, where report.md is the report."""
    return tool_def if ctx.deps.project is None else None


async def _workspace_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the workspace tools unless the turn has an exec config and a project.

    Materializing the checkout and reading its files are needed from the
    first scoping turn on, so these are not held back by stage.
    """
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
    return tool_def if active else None


async def _exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the run-output tools until post-oracle, on top of the workspace gate.

    A network to promote and figures to attach exist only once a run has
    settled.
    """
    deps = ctx.deps
    active = (
        deps.exec_config is not None
        and deps.project is not None
        and deps.project.stage == "post-oracle"
    )
    return tool_def if active else None


async def _project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide create_workspace and list_workflow_configs unless the turn has a
    project.

    Unlike the other exec tools, all three only reach the app's own back
    channel (a queued Prefect git clone, a config listing, or a run dispatch
    over it), so none needs an exec config to be safe to expose. run_config
    is available in light mode as well as study.
    """
    return tool_def if ctx.deps.project is not None else None


@agent.instructions
def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree.

    The working-directory and clone guidance applies whenever a project
    exists, exec on or off, since create_workspace only queues an app-owned
    clone.
    """
    deps = ctx.deps
    if deps.project is None:
        return ""
    return project_instructions_text(
        _project_dir_path(deps.project),
        deps.project.workflow_url,
        deps.project.workspace_status,
        deps.project.workspace_error,
    )


agent.instructions(study_instructions)
agent.instructions(chat_instructions)


@agent.instructions
def session_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Extra instructions the user set for this session."""
    return ctx.deps.instructions or ""


@agent.tool(prepare=_chat_only)
async def save_report(
    ctx: RunContext[TurnDeps], name: str, markdown: str
) -> dict[str, Any]:
    """Save a markdown report into the app. Returns the created report reference."""
    response = await ctx.deps.http.post(
        f"{ctx.deps.app_base_url}/api/v1/agent/reports",
        headers=_headers(ctx.deps),
        json={"name": name, "markdown": markdown},
    )
    response.raise_for_status()
    return json_dict(response)


@agent.tool
async def activate_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, Any]:
    """Turn on a guided skill (e.g. "study") for the rest of the session.

    Call this ONLY after the user has confirmed they want the guided study,
    never on your own initiative from a suggestion you made in prose. It
    takes effect starting the next turn.
    """
    return await activate_skill_impl(ctx.deps, skill)


@agent.tool(prepare=_project_present)
async def list_workflow_configs(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow.

    Reads the actual clone, so this is what to use to find a real configfile
    (e.g. config/test/config.validator.yaml) and to answer "what can I run
    here".
    """
    return await list_workflow_configs_impl(ctx.deps)


@agent.tool(prepare=_project_present)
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


@agent.tool(prepare=_project_present)
async def workspace_status(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Where the project's workflow clone stands.

    Returns {"status": ...} with "pending" while a clone runs, "ready" once the
    checkout exists, "failed" with the reason under "error" when the last clone
    attempt failed, or "absent" when none was requested. Call it to check on a
    clone create_workspace queued, before reading files from the checkout.
    """
    return await workspace_status_impl(ctx.deps)


@agent.tool(prepare=_exec_enabled)
async def promote_network(
    ctx: RunContext[TurnDeps], path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file (.nc, .h5 or .xlsx) into a saved network.

    The path is relative to the project directory. Pass run_id to record the run
    that produced it. Returns the created network's id and name.
    """
    return await promote_network_impl(ctx.deps, path, run_id)


@agent.tool(prepare=_workspace_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@agent.tool(prepare=_workspace_enabled)
async def show_assumptions(
    ctx: RunContext[TurnDeps],
    technologies: list[str] | None = None,
    horizons: list[int] | None = None,
) -> dict[str, Any]:
    """Show the techno-economic assumptions the run will use as a chart.

    The app draws it from the workflow's technology-data costs with the cost
    config applied: investment, storage, fuel cost and efficiency per
    technology and planning year, in sector blocks, shown inline in the
    conversation. Without `technologies` a nested planner picks the rows
    and the blocks from the study framing (the tracker, its topic and
    carrier cards) on top of the electricity config's carriers and the
    tracker's sectors; pass `technologies` only when the user names them.
    Omit `horizons` for the tracker's settled planning_horizons. Returns
    the figure reference, `numbers` per horizon and technology (what to
    quote to the user), `plan` (what was drawn), `notes` (what a plan lost,
    which tracker assumptions were ignored) and `planner` (its summary to
    relay, or why it was skipped or failed). A default the user accepts
    needs no tracker entry; a changed value goes under the tracker's
    assumptions key and the next call draws it, marked.
    """
    return await show_assumptions_planned(
        ctx.deps, technologies, horizons, usage=ctx.usage, parent_id=ctx.tool_call_id
    )


@agent.tool(prepare=_exec_enabled)
async def attach_figure(
    ctx: RunContext[TurnDeps],
    path: str,
    name: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Attach a figure file from the project dir to the chat.

    A `.json` file is a chart following the figure.json contract (see the
    figure guide in your instructions); `.png`, `.svg` and `.html` files are
    shown as static files. The path is relative to the project directory.
    Pass `figure_id` from a prior attach to update that chart in place
    instead of creating a new one, the edit path for a revised chart. A
    rejected chart lists every finding with its JSON path and the fix;
    correct them and retry. Returns the created figure's reference, which is
    shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption, figure_id)
