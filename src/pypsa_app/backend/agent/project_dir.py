"""Project-directory readiness: the exec/project prepare-gates and the path
guards every project-scoped tool shares.

Split out of `agent.tools` so the toolset modules can import these without
importing `agent.tools` itself, which would cycle back. Nothing here imports
`agent.tools`.
"""

from pathlib import Path
from typing import Any, NamedTuple

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import STUDY_SKILL
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions
from runner.percall.models import ExecConfig


async def exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the exec tools unless the turn has an exec config and a project."""
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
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


# The `.pypsa-app` literal below is #297's conformance item: the agent layer may
# not import `workdir`, so the control dir's name stays restated here until that
# issue gives it a seam. `test_app_layout_is_named_only_by_workdir` allowlists it.
def safe_read_path(root: Path, user_path: str) -> Path:
    """Resolve a read target, refusing the app's `.pypsa-app` control dir.

    Other dot paths (`.snakemake/`) stay readable.
    """
    resolved = safe_path(root, user_path)
    lexical = Path(user_path).parts
    rel = resolved.relative_to(root.resolve()).parts
    if any(part.casefold() == ".pypsa-app" for part in (*lexical, *rel)):
        msg = f"Path {user_path!r} is app-internal and not readable."
        raise ModelRetry(msg)
    return resolved


def safe_write_path(root: Path, user_path: str) -> Path:
    """Resolve a model-supplied write target, refusing dot-prefixed segments.

    Follows the dot-segment rule of the app's `resolve_visible`, which the
    agent cannot import, but allows a `..` that stays inside the root. The
    fully resolved path is returned, so a write never goes through a link.
    """
    resolved = safe_path(root, user_path)
    lexical = [part for part in Path(user_path).parts if part != ".."]
    rel = resolved.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in (*lexical, *rel)):
        msg = (
            f"Path {user_path!r} has a dot-prefixed segment. Dot paths are "
            "app-internal and not writable, pick a visible path."
        )
        raise ModelRetry(msg)
    return resolved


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
        result = await calls.workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec_config, root


class LiveRun(NamedTuple):
    """The project's live run, as the session sees it."""

    run_id: str
    status: str
    name: str | None
    cancellable: bool


async def live_run(deps: TurnDeps) -> LiveRun | None:
    """The project's live run, or None when idle.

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
    if live.run_id is None:
        return None
    return LiveRun(
        run_id=str(live.run_id),
        status=str(live.status),
        name=live.name,
        cancellable=live.cancellable,
    )


async def live_run_or_error(deps: TurnDeps) -> LiveRun | dict[str, Any] | None:
    """`live_run`, or the `{"error": ...}` tool result when the lookup fails."""
    try:
        return await live_run(deps)
    except CallError as e:
        return await calls.error_result(deps, e)
