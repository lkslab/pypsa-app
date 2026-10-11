"""The plain static-image attach: `attach_figure` posts a project-dir
`.png`/`.svg` straight through as a session-scoped chat figure. Needs both an
exec config and a project, the same gating as the other exec tools.
"""

from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import back_channel
from agent.deps import TurnDeps
from agent.project_dir import require_project_dir as _require_project_dir
from agent.project_dir import results_ready as _results_ready
from agent.project_dir import safe_path as _safe_path
from runner.percall.files import open_verified as _open_verified

figure_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def attach_figure_impl(
    deps: TurnDeps, path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Post a project-dir figure file to the back-channel, returning its reference."""
    _, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    try:
        with _open_verified(target) as handle:
            data = handle.read()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    return await back_channel(
        deps,
        "POST",
        "/agent/figures",
        data={"name": name, "caption": caption},
        files={"file": (target.name, data)},
    )


@figure_toolset.tool(prepare=_results_ready, retries=2)
async def attach_figure(
    ctx: RunContext[TurnDeps], path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Attach a project-dir image file (`.png` or `.svg`) to the chat.

    The path is relative to the project directory. A chart belongs
    to create_chart instead: this tool is for a plain static image. Returns
    the created figure's reference, shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption)
