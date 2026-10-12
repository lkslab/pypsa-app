"""Custom figure bundle tools plus the plain static-image attach.

`create_figure`/`regenerate_figure` run a script through the VM (the
project's network records mounted read-only) and hand its `figure.json`
output to the project-figures back channel, which validates and stores it;
`attach_chart_impl` posts a `figure.json` an analyst wrote by hand as a
scriptless bundle the same way; `attach_figure` instead posts a project-dir
`.png`/`.svg` straight through as a session-scoped chat figure, no script
involved. All of them need both an exec config and a project, the same
gating as the other exec tools.
"""

import json
from pathlib import Path
from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, back_channel, error_result, send
from agent.deps import TurnDeps, back_channel_error, json_dict
from agent.deps import headers as _headers
from agent.project_dir import exec_enabled as _exec_enabled
from agent.project_dir import live_run_or_error
from agent.project_dir import require_project_dir as _require_project_dir
from agent.project_dir import results_ready as _results_ready
from agent.project_dir import safe_path as _safe_path
from runner.percall.executor import ExecutorError
from runner.percall.figure_run import run_figure_script
from runner.percall.files import open_verified as _open_verified

# How much of a failing script's stderr rides along with its ModelRetry, so a
# traceback stays legible without ballooning the model's context.
_STDERR_TAIL_CHARS = 4000

figure_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def _knowledge_paths(deps: TurnDeps) -> list[Path]:
    """The knowledge root a script may read: a playground script imports the
    toy models from it. Empty without a knowledge config."""
    return [Path(deps.knowledge.root)] if deps.knowledge is not None else []


def _run_error(error: str | None, stderr: str) -> str:
    """A failed script run's error plus a bounded stderr tail, for a ModelRetry."""
    tail = stderr[-_STDERR_TAIL_CHARS:]
    return f"{error}\n{tail}" if tail else str(error)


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
    # A 422 carries one rejection finding per line (JSON path plus fix), the
    # figure.json validator's output verbatim.
    return await back_channel(
        deps,
        "POST",
        "/agent/figures",
        data={"name": name, "caption": caption},
        files={"file": (target.name, data)},
    )


async def attach_chart_impl(
    deps: TurnDeps,
    path: str,
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Post a project-dir `figure.json` as a scriptless project figure bundle.

    `name` is the anchor name the chart is labelled with, recorded on the
    bundle; `figure_id` names a bundle of this project to replace in place,
    the edit path for a revised chart. Returns the bundle reference, the
    `::figure` directive included.
    """
    _, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    if target.suffix.lower() != ".json":
        msg = (
            f"{path!r} is not a figure.json; a chart is a figure.json, "
            "a static image goes through attach_figure"
        )
        raise ModelRetry(msg)
    try:
        data = target.read_bytes()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    try:
        if figure_id is None:
            meta = {"title": title, "caption": caption, "anchor": name}
            response = await deps.http.post(
                f"{deps.app_base_url}/api/v1/agent/project-figures",
                headers=_headers(deps),
                data={"script": "", "meta": json.dumps(meta)},
                files={"file": ("figure.json", data)},
            )
        else:
            response = await deps.http.put(
                f"{deps.app_base_url}/api/v1/agent/project-figures/{figure_id}",
                headers=_headers(deps),
                files={"file": ("figure.json", data)},
            )
    except httpx.HTTPError as e:
        msg = f"Could not attach the chart: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        # A 422 carries one rejection finding per line (JSON path plus fix),
        # the figure.json validator's output verbatim.
        raise ModelRetry(back_channel_error(response))
    return json_dict(response)


async def create_figure_impl(
    deps: TurnDeps,
    script: str,
    title: str,
    subtitle: str = "",
    caption: str = "",
    source: str = "",
    networks: list[str] | None = None,
) -> dict[str, Any]:
    """Run a figure script and post its output as a new project figure bundle.

    A non-ok run (a nonzero exit, a timeout, or an output that fails the
    runner's own file checks) never reaches the back channel: it raises a
    `ModelRetry` naming the failure and a stderr tail instead.
    """
    exec_config, _root = await _require_project_dir(deps)
    if deps.project is None:  # pragma: no cover, tool hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    try:
        result = await run_figure_script(
            deps.executor,
            script=script,
            exec_config=exec_config,
            project=deps.project,
            readonly_paths=_knowledge_paths(deps),
            workdir_readonly=live is not None,
        )
    except ExecutorError as e:
        return {"error": e.detail}
    if not result.ok:
        raise ModelRetry(_run_error(result.error, result.stderr))
    meta = {
        "title": title,
        "subtitle": subtitle,
        "caption": caption,
        "source": source,
        "networks": networks or [],
    }
    figure_json = (result.figure_json or "").encode()
    # A 422 carries the figure.json validator's rejection findings.
    return await back_channel(
        deps,
        "POST",
        "/agent/project-figures",
        data={"script": script, "meta": json.dumps(meta)},
        files={"file": ("figure.json", figure_json)},
    )


async def regenerate_figure_impl(deps: TurnDeps, figure_id: str) -> dict[str, Any]:
    """Rerun a stored figure bundle's script in place, so every reference updates."""
    exec_config, _root = await _require_project_dir(deps)
    if deps.project is None:  # pragma: no cover, tool hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    try:
        detail = await send(deps, "GET", f"/agent/project-figures/{figure_id}")
    except BackChannelError as e:
        return await error_result(deps, e)
    body = json_dict(detail)
    if not body.get("meta", {}).get("regenerable", True):
        msg = (
            f"figure {figure_id} was drawn by the app from its network data and "
            "has no script to rerun; draw it again instead"
        )
        raise ModelRetry(msg)
    script = body["script"]

    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    try:
        result = await run_figure_script(
            deps.executor,
            script=script,
            exec_config=exec_config,
            project=deps.project,
            readonly_paths=_knowledge_paths(deps),
            workdir_readonly=live is not None,
        )
    except ExecutorError as e:
        return {"error": e.detail}
    if not result.ok:
        raise ModelRetry(_run_error(result.error, result.stderr))

    figure_json = (result.figure_json or "").encode()
    return await back_channel(
        deps,
        "PUT",
        f"/agent/project-figures/{figure_id}",
        files={"file": ("figure.json", figure_json)},
    )


@figure_toolset.tool(prepare=_results_ready, retries=2)
async def attach_figure(
    ctx: RunContext[TurnDeps], path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Attach a project-dir image file (`.png` or `.svg`) to the chat.

    The path is relative to the project directory. A chart artifact belongs
    to create_figure instead: this tool is for a plain static image. Returns
    the created figure's reference, shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption)


@figure_toolset.tool(prepare=_exec_enabled, retries=1)
async def create_figure(
    ctx: RunContext[TurnDeps],
    script: str,
    title: str,
    subtitle: str = "",
    caption: str = "",
    source: str = "",
    networks: list[str] | None = None,
) -> dict[str, Any]:
    """Run a Python script that writes a figure.json chart, and store it as a
    project figure bundle referenced from chat and Findings alike.

    networks are record paths from list_networks. The script reads a
    network's record at that path from the project directory (parquet, via
    pandas, pyarrow or duckdb) read-only, and must write the figure.json
    result to sys.argv[1]. A failing script or a chart the validator rejects
    gets one retry round with the findings; fix the script and call this
    again. Returns the created figure's id; file it in Findings with
    `edit_report` when it carries a point.
    """
    return await create_figure_impl(
        ctx.deps, script, title, subtitle, caption, source, networks
    )


@figure_toolset.tool(prepare=_exec_enabled, retries=1)
async def regenerate_figure(
    ctx: RunContext[TurnDeps], figure_id: str
) -> dict[str, Any]:
    """Rerun a figure bundle's stored script in place, refreshing its chart.

    Every chat message and Findings block referencing this figure_id
    updates to the new output. Use this instead of create_figure when the
    script itself is unchanged and only the underlying data may have moved.
    """
    return await regenerate_figure_impl(ctx.deps, figure_id)
