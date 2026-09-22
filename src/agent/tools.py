"""The study consultant agent and its own tools.

Most tools call the pypsa-app API or dispatch a nested agent. The project
floor (networks, the workflow clone, `read_file`, `activate_skill`) lives in
`agent.project_tools`, a toolset shared with Bob (`agent.bob`); what stays
here is study-flavoured: `save_report` shows only without a project (a
project's report is report.md), `show_assumptions` charts the workflow's
cost config and needs an exec config and a project, and the two tools that
hand a run's outputs to the app, `promote_network` and `attach_figure`,
wait for post-oracle on top of that.
"""

import logging
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.artifact_tools import artifact_toolset
from agent.assumptions_planner import show_assumptions_planned
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.deps import TurnDeps, json_dict
from agent.deps import headers as _headers
from agent.interview import (
    CONSULTANT,
    chat_instructions,
    project_instructions_text,
    study_instructions,
)
from agent.project_tools import project_toolset, workspace_enabled
from agent.report_tools import report_toolset
from agent.run_tools import run_toolset
from agent.runner_tools import runner_toolset
from agent.scope_tools import scope_toolset
from agent.skills import skill_descriptions
from agent.workdir import (
    _project_dir_path,
    attach_figure_impl,
    promote_network_impl,
)

logger = logging.getLogger(__name__)

INSTRUCTIONS = CONSULTANT + "\nSkills the user can activate:\n" + skill_descriptions()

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
        project_toolset,
    ],
)


async def _chat_only(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide `save_report` in a project session, where report.md is the report."""
    return tool_def if ctx.deps.project is None else None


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


@agent.tool(prepare=_exec_enabled)
async def promote_network(
    ctx: RunContext[TurnDeps], path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file (.nc, .h5 or .xlsx) into a saved network.

    The path is relative to the project directory. Pass run_id to record the run
    that produced it. Returns the created network's id and name.
    """
    return await promote_network_impl(ctx.deps, path, run_id)


@agent.tool(prepare=workspace_enabled)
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
    and the blocks from the study framing (the specs, its topic and
    carrier cards) on top of the electricity config's carriers and the
    specs' sectors; pass `technologies` only when the user names them.
    Omit `horizons` for the specs' settled planning_horizons. Returns
    the figure reference, `numbers` per horizon and technology (what to
    quote to the user), `plan` (what was drawn), `notes` (what a plan lost,
    which specs assumptions were ignored) and `planner` (its summary to
    relay, or why it was skipped or failed). A default the user accepts
    needs no specs entry; a changed value goes under the specs'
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
