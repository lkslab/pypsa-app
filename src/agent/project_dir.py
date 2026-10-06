"""Project-directory readiness: the exec/project prepare-gates and the path
guards every project-scoped tool shares.

Split out of `agent.tools` so `agent.plot_tools` and `agent.figure_tools` can
import these without importing `agent.tools` itself, which would cycle back
(`tools.py` imports `plot_toolset`/`figure_toolset` to assemble the
consultant `Agent`). Nothing here imports `agent.tools`.
"""

import os
import stat
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.back_channel import (
    BackChannelError,
    error_result,
    send,
    workflow_not_ready,
)
from agent.context import STUDY_SKILL
from agent.deps import TurnDeps, json_dict
from agent.schemas import ExecConfig, ProjectDirInfo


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

    Follows the dot-segment rule of the app's `_resolve_visible`, which the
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


class FileChangedError(OSError):
    """The file at a checked path changed identity before it could be opened."""


def open_verified(resolved: Path) -> BinaryIO:
    """Open an already-resolved path for reading, so a symlink swapped in
    after the path check is refused instead of followed.

    lstat first (a final-component swap that already happened shows up as a
    non-regular file), open with `O_NOFOLLOW` (a swap landing between the
    lstat and the open fails with ELOOP), then confirm via fstat that the
    opened file is the very inode the lstat saw, which also catches an
    intermediate directory swapped for a symlink in that same window. An
    intermediate-directory swap that fully lands before the lstat is out of
    this helper's reach.
    """
    st = resolved.lstat()
    if not stat.S_ISREG(st.st_mode):
        msg = "not a regular file"
        raise FileChangedError(msg)
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        msg = "the file changed while being opened"
        raise FileChangedError(msg)
    return os.fdopen(fd, "rb")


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


class LiveRun(NamedTuple):
    """The project's live run, as the back channel reports it."""

    run_id: str
    status: str
    name: str | None
    cancellable: bool


async def live_run(deps: TurnDeps) -> LiveRun | None:
    """The project's live run, or None when idle.

    A back-channel failure raises `BackChannelFailure`, so a caller guarding
    a write fails closed.
    """
    body = json_dict(await send(deps, "GET", "/workdir/live-run"))
    if body.get("run_id") is None:
        return None
    return LiveRun(
        run_id=str(body["run_id"]),
        status=str(body["status"]),
        name=body.get("name"),
        cancellable=bool(body["cancellable"]),
    )


async def live_run_or_error(deps: TurnDeps) -> LiveRun | dict[str, Any] | None:
    """`live_run`, or the `{"error": ...}` tool result when the lookup fails."""
    try:
        return await live_run(deps)
    except BackChannelError as e:
        return await error_result(deps, e)
