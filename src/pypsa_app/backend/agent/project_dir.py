"""Project-directory readiness: the exec/project prepare-gates every
project-scoped tool shares.

Split out of `agent.tools` so the toolset modules can import these without
importing `agent.tools` itself, which would cycle back. Nothing here imports
`agent.tools`.
"""

from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import STUDY_SKILL
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions


async def exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the exec tools unless the turn has an executor, exec config and project."""
    deps = ctx.deps
    active = (
        deps.exec_config is not None
        and deps.executor is not None
        and deps.project is not None
    )
    return tool_def if active else None


def study_loaded(deps: TurnDeps) -> bool:
    """Whether the study skill is loaded on this turn."""
    return STUDY_SKILL in deps.skills


async def bundle_ready(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Show submit_bundle only once the study has reached pre-bundle."""
    project = ctx.deps.project
    ready = project is not None and project.stage in ("pre-bundle", "post-oracle")
    return tool_def if ready else None


async def results_ready(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """`exec_enabled`, and under the study only once it is post-oracle."""
    if await exec_enabled(ctx, tool_def) is None:
        return None
    project = ctx.deps.project
    if not study_loaded(ctx.deps) or (
        project is not None and project.stage == "post-oracle"
    ):
        return tool_def
    return None


async def project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide list_networks, clone_workflow, run_config, monitor,
    list_chart_sources and create_chart unless the turn has a project.

    Each reaches a project-scoped service and needs no exec config.
    """
    return tool_def if ctx.deps.project is not None else None


def project_dir_path(project: ProjectDirInfo) -> Path:
    """The project directory the session's exec tools operate in."""
    return Path(project.workdir)


async def require_project_dir(deps: TurnDeps) -> tuple[ExecConfig, Path]:
    """The active project directory, or a retryable error the model can act on."""
    if (
        deps.exec_config is None or deps.executor is None
    ):  # pragma: no cover, tools hidden without exec
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    root = project_dir_path(deps.project)
    # Also keeps the write tools from planting a directory tree outside any
    # git checkout before clone_workflow has materialized the workdir.
    if not root.is_dir():
        result = await calls.workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec_config, root


async def live_run(deps: TurnDeps) -> str | None:
    """The project's live run id, or None when idle.

    A failed lookup raises `CallError`, so a caller guarding a write fails
    closed.
    """
    live = await calls.call(
        deps,
        lambda db, _access: turn_actions.session_live_run(
            db, calls.session_of(db, deps)
        ),
        action="live_run",
        write=False,
    )
    return None if live.run_id is None else str(live.run_id)


async def live_run_or_error(deps: TurnDeps) -> str | dict[str, Any] | None:
    """`live_run`, or the `{"error": ...}` tool result when the lookup fails."""
    try:
        return await live_run(deps)
    except CallError as e:
        return await calls.error_result(deps, e)
