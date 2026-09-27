"""Project-directory readiness: the exec/project prepare-gates and the
"workflow not ready" refusal every project-scoped tool shares.

Split out of `agent.tools` so `agent.plot_tools` and `agent.figure_tools` can
import these without importing `agent.tools` itself, which would cycle back
(`tools.py` imports `plot_toolset`/`figure_toolset` to assemble the
consultant `Agent`). Nothing here imports `agent.tools`.
"""

from pathlib import Path
from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict
from agent.deps import headers as _headers
from agent.schemas import ExecConfig, ProjectDirInfo

# The 409 detail the backend raises (projects/workdir.py, workflow_configs.py)
# when a route needs the workflow checkout and it is not there yet.
WORKFLOW_NOT_READY_DETAIL = "workflow not ready"

# The fixed name arm_monitor gives the workflow clone's own task monitor
# (backchannel/workflow.py), so a not-ready site can pick it out of
# deps.monitors.armed instead of treating any armed task monitor as it.
WORKFLOW_CLONE_TASK_NAME = "workflow clone"


async def exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the exec tools unless the turn has an exec config and a project."""
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
    return tool_def if active else None


async def project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide clone_workflow, list_workflow_configs, run_config, query_network,
    list_plots and render_plot unless the turn has a project.

    Unlike the other exec tools, none of these needs an exec config to be
    safe to expose. clone_workflow, list_workflow_configs and run_config
    only reach the app's own back channel (a queued Prefect git clone, a
    config listing, or a run dispatch over it), and query_network/list_plots/
    render_plot only read a network's record through the app's own back
    channel too. run_config is available in light mode as well as study.
    """
    return tool_def if ctx.deps.project is not None else None


def project_dir_path(project: ProjectDirInfo) -> Path:
    """The project directory the session's exec tools operate in."""
    return Path(project.workdir)


def safe_path(root: Path, user_path: str) -> Path:
    """Resolve a model-supplied path inside the project dir, rejecting escapes."""
    if Path(user_path).is_absolute():
        msg = f"Path must be relative to the project directory, got {user_path!r}."
        raise ModelRetry(msg)
    resolved = (root / user_path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        msg = f"Path {user_path!r} escapes the project directory."
        raise ModelRetry(msg)
    return resolved


def safe_write_path(root: Path, user_path: str) -> Path:
    """Resolve a model-supplied write target, refusing dot-prefixed segments.

    Dot paths (`.git/`, `.pypsa-app/`) hold git and app state the host acts
    on, so no write tool may reach them, whether named directly or through a
    symlink. The rule mirrors the app's `_resolve_visible` in
    `projects/workdir.py`, duplicated because the agent cannot import it.
    A symlink leaf that survives the checks is unlinked, so the write lands
    in a fresh file rather than through the link.
    """
    resolved = safe_path(root, user_path)
    lexical = Path(user_path).parts
    rel = resolved.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in (*lexical, *rel)):
        msg = (
            f"Path {user_path!r} has a dot-prefixed segment. Dot paths are "
            "app-internal and not writable, pick a visible path."
        )
        raise ModelRetry(msg)
    target = (root / user_path).parent.resolve() / Path(user_path).name
    if target.is_symlink():
        target.unlink()
    return target


async def workflow_not_ready(deps: TurnDeps) -> dict[str, Any]:
    """The shared not-ready result, read live off GET /agent/workflow.

    `failed` names the last clone attempt's error and points back at
    clone_workflow. `cloning` with an armed clone-task monitor in
    `deps.monitors` halts the turn, the session resumes once that monitor
    fires. With no such monitor it just says a clone is already running.
    `absent` just points at clone_workflow, nothing to wait on yet.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/workflow", headers=_headers(deps)
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    if not response.is_success:
        detail = back_channel_error(response)
        return {"error": f"Could not read the workflow status: {detail}"}
    body = json_dict(response)
    status = body["status"]
    armed = deps.monitors.armed if deps.monitors is not None else []
    task_monitor = next(
        (m for m in armed if m.kind == "task" and m.name == WORKFLOW_CLONE_TASK_NAME),
        None,
    )
    if status == "failed":
        message = (
            f"workflow clone failed: {body['error']}. Call clone_workflow to retry."
        )
    elif status == "ready":
        # The clone can land between a caller's own 409 (already in
        # progress) and this follow-up read, so `ready` is reachable here
        # too: tell the model to retry its call instead of re-cloning.
        message = "workflow clone just landed, retry the call"
    elif status == "cloning" and task_monitor is not None:
        halt_turn(deps, f"monitor {task_monitor.id} armed on task {task_monitor.name}")
        message = (
            f"workflow not ready: monitor {task_monitor.id} on the clone task is "
            "armed, the session resumes when it lands"
        )
    elif status == "cloning":
        message = "workflow clone in progress, wait for it"
    else:
        message = "workflow not ready, call clone_workflow first"
    return {"error": message}


async def require_project_dir(deps: TurnDeps) -> tuple[ExecConfig, Path]:
    """The active project directory, or a retryable error the model can act on."""
    if deps.exec_config is None:  # pragma: no cover, tools hidden without exec config
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    root = project_dir_path(deps.project)
    # Also keeps the write tools from planting a directory tree outside any
    # git checkout before clone_workflow has materialized the workdir.
    if not root.is_dir():
        result = await workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec_config, root
