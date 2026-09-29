"""What the workdir and run tools do, behind the agents that call them.

The consultant keeps only the workflow tools (materialize the checkout,
read a file) and the two that hand a run's outputs to the app (promote a
network, attach a figure); the diagnostician runs the shell, the editors
and the dry run from here. One module so both agents call the same code
and the executor seam is crossed in one place.
"""

import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
from pydantic_ai import ModelRetry

from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict, json_list
from agent.deps import headers as _headers
from agent.executor import ExecResult, ExecutorError, JobClass, stage_path
from agent.project_dir import (
    WORKFLOW_CLONE_TASK_NAME,
    WORKFLOW_NOT_READY_DETAIL,
    open_verified,
    workflow_not_ready,
)
from agent.project_dir import safe_write_path as _safe_write_path
from agent.schemas import ArmedMonitor, ExecConfig, MonitorContext, ProjectDirInfo

logger = logging.getLogger(__name__)


def _project_dir_path(project: ProjectDirInfo) -> Path:
    """The project directory the session's exec tools operate in."""
    return Path(project.workdir)


def _require_project_dir(deps: TurnDeps) -> tuple[ExecConfig, Path]:
    """The active project directory, or a retryable error the model can act on."""
    if deps.exec_config is None:  # pragma: no cover, tools hidden without exec config
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    root = _project_dir_path(deps.project)
    # Also keeps the write tools from planting a directory tree outside any
    # git checkout before clone_workflow has materialized the workdir.
    if not root.is_dir():
        msg = (
            "The project workflow does not exist yet. "
            "Call clone_workflow to materialize it first."
        )
        raise ModelRetry(msg)
    return deps.exec_config, root


def _safe_path(root: Path, user_path: str) -> Path:
    """Resolve a model-supplied path inside the project dir, rejecting escapes."""
    if Path(user_path).is_absolute():
        msg = f"Path must be relative to the project directory, got {user_path!r}."
        raise ModelRetry(msg)
    resolved = (root / user_path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        msg = f"Path {user_path!r} escapes the project directory."
        raise ModelRetry(msg)
    return resolved


def _exec_result(result: ExecResult) -> dict[str, Any]:
    return result.model_dump()


async def _run_exec(
    deps: TurnDeps,
    exec_config: ExecConfig,
    argv: list[str],
    root: Path,
    *,
    timeout: int | None = None,  # noqa: ASYNC109 asyncio, not trio/anyio
    job: JobClass = "tool",
    stage: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one exec-tool command, reporting an `ExecutorError` as `{"error": ...}`.

    `timeout` defaults to the tool-call timeout. The dry-run job class passes
    its own (`exec_config.dryrun_timeout`) instead.
    """
    try:
        result = await deps.executor.run(
            argv,
            root,
            timeout if timeout is not None else exec_config.timeout,
            exec_config.output_cap,
            job=job,
            stage=stage,
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


# Re-exported for this module's other call sites. Canonical helper lives in
# agent.deps beside headers(), shared with plotter.py.
_back_channel_error = back_channel_error


async def clone_workflow_impl(
    deps: TurnDeps,
    url: str | None = None,
    ref: str | None = None,
    *,
    model: str | None = None,
) -> dict[str, Any]:
    """Clone the project's workflow through the app, in the background.

    `model` names a catalog entry, `url` a git URL; neither means the app's
    default. The clone lands as a task the app arms a monitor on. The turn
    carries on, only the checkout gate (`workflow_not_ready`) halts on it.
    """
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/workflow",
            headers=_headers(deps),
            json={"workflow": model or url, "ref": ref},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not clone the workflow: {e}"}
    if response.is_success:
        body = json_dict(response)
        # The turn's monitor snapshot predates this dispatch, so record the
        # armed monitor here for the checkout gate to halt on within the turn.
        if body.get("monitor_id") is not None:
            if deps.monitors is None:
                deps.monitors = MonitorContext()
            deps.monitors.armed.append(
                ArmedMonitor(
                    id=str(body["monitor_id"]),
                    kind="task",
                    subject_id=str(body["task_id"]),
                    name=WORKFLOW_CLONE_TASK_NAME,
                    started_at=datetime.now(tz=UTC).isoformat(),
                )
            )
        return body
    detail = _back_channel_error(response)
    if response.status_code == HTTPStatus.CONFLICT:
        if "already has a workflow" in detail:
            return {"status": "ready"}
        if "already in progress" in detail:
            return await workflow_not_ready(deps)
    return {"error": detail}


async def list_workflow_configs_impl(deps: TurnDeps) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/workflow-configs",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not list workflow configs: {e}"}
    if response.is_success:
        return json_dict(response)
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and detail == WORKFLOW_NOT_READY_DETAIL
    ):
        return await workflow_not_ready(deps)
    return {"error": detail}


async def workflow_status_impl(deps: TurnDeps) -> dict[str, Any]:
    """The project's clone status through the app: cloning, ready, failed or absent."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/workflow", headers=_headers(deps)
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    if not response.is_success:
        return {"error": _back_channel_error(response)}
    body = json_dict(response)
    result: dict[str, Any] = {"status": body.get("status")}
    if body.get("error"):
        result["error"] = body["error"]
    return result


async def write_session_file_impl(
    deps: TurnDeps, path: str, content: str
) -> dict[str, Any]:
    """Write a session file through the app, the source of a bundle `data`
    change. The path is session-relative, as the change's `source` names it."""
    try:
        response = await deps.http.put(
            f"{deps.app_base_url}/api/v1/agent/files/{path}",
            headers=_headers(deps),
            json={"content": content},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not write session file {path!r}: {e}"}
    if not response.is_success:
        return {"error": _back_channel_error(response)}
    return json_dict(response)


async def read_session_file_impl(deps: TurnDeps, path: str) -> str:
    """A session file's text through the app, or the error naming why not."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/files/{path}", headers=_headers(deps)
        )
    except httpx.HTTPError as e:
        return f"Could not read session file {path!r}: {e}"
    if not response.is_success:
        return _back_channel_error(response)
    return str(json_dict(response).get("content", ""))


async def snakemake_impl(
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    *,
    execute: bool = False,
) -> dict[str, Any]:
    """Dry-run snakemake locally, or dispatch a real run through the app."""
    if not execute:
        exec_config, root = _require_project_dir(deps)
        # -n is owned by the tool and prepended, so a bare no-dry-run call is
        # impossible; --configfile takes several files, so it goes last or it
        # would swallow the targets. Run through pixi so the dry-run resolves
        # the project's own pixi.lock environment.
        argv = (
            ["pixi", "run", "snakemake", "-n"]
            + (extra_args or [])
            + (targets or [])
            + (["--configfile", configfile] if configfile else [])
        )
        return await _run_exec(
            deps,
            exec_config,
            argv,
            root,
            timeout=exec_config.dryrun_timeout,
            job="dryrun",
        )
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/runs",
            headers=_headers(deps),
            json={
                "configfile": configfile,
                "targets": targets,
                "snakemake_args": extra_args,
                "backend_id": None,
            },
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not dispatch the run: {e}"}
    if response.is_success:
        body = json_dict(response)
        if body.get("monitor_id") is not None:
            halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
        return body
    return {"error": _back_channel_error(response)}


# A run past one of these never moves again, so a monitor watching it has
# either already fired or never will.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


async def get_run_status_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Fetch a dispatched run's status through the app.

    A non-terminal status on a run `deps.monitors` already watches halts the
    turn instead of returning, so the model never polls a monitored run
    itself. A non-terminal status on an unmonitored run adds a hint to call
    `monitor` instead of halting, since nothing is watching it yet.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/runs/{run_id}",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not fetch run status: {e}"}
    if not response.is_success:
        return {"error": _back_channel_error(response)}
    body = json_dict(response)
    if body.get("status") not in _TERMINAL_RUN_STATUSES:
        server_run_id = body.get("run_id", run_id)
        armed = deps.monitors.armed if deps.monitors is not None else []
        monitor = next(
            (m for m in armed if m.kind == "run" and m.subject_id == server_run_id),
            None,
        )
        if monitor is not None:
            halt_turn(deps, f"monitor {monitor.id} armed on run {monitor.name}")
        else:
            body["hint"] = f"call monitor({server_run_id}) to be woken when it settles"
    return body


async def monitor_impl(
    deps: TurnDeps,
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm an explicit watch over a run or task through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/monitors",
            headers=_headers(deps),
            json={"subject_id": subject_id, "timeout": timeout},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not arm the monitor: {e}"}
    if response.is_success:
        body = json_dict(response)
        halt_turn(deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
        return body
    return {"error": _back_channel_error(response)}


async def query_network_impl(deps: TurnDeps, network: str, sql: str) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/{network}/query",
            headers=_headers(deps),
            json={"sql": sql},
        )
    except httpx.HTTPError as e:
        msg = f"Could not query the network: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(back_channel_error(response))
    return json_dict(response)


async def run_python_impl(deps: TurnDeps, script: str) -> dict[str, Any]:
    """Run a Python script, staged through the executor into the project dir.

    Nothing is written by this process. Under the microVM runtime the script
    lands in the guest's throwaway `.pypsa-app` shadow, under the local
    backing the executor removes its temp file after the call.
    """
    exec_config, root = _require_project_dir(deps)
    script_rel = stage_path(".py")
    return await _run_exec(
        deps,
        exec_config,
        [exec_config.python, str(root / script_rel)],
        root,
        stage={script_rel: script},
    )


# split on whitespace and shell separators so snakemake matches as a whole token
_SHELL_TOKENS = re.compile(r"[\s;&|()<>]+")
_DRY_RUN_FLAGS = frozenset(
    {
        "-n",
        "--dry-run",
        "--dryrun",
        "--lint",
        "--dag",
        "--unlock",
        "--version",
        "--help",
    }
)


def _is_foreground_snakemake(command: str) -> bool:
    """True when the command runs snakemake without a dry-run-class flag."""
    tokens = _SHELL_TOKENS.split(command)
    # Match on the token's filename so a path-qualified snakemake is caught too.
    if not any(PurePosixPath(t).name == "snakemake" for t in tokens):
        return False
    return not any(
        token in _DRY_RUN_FLAGS or token.startswith("--list") for token in tokens
    )


async def run_shell_impl(deps: TurnDeps, command: str) -> dict[str, Any]:
    """Run a shell command with the project dir as working directory."""
    exec_config, root = _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. Use the "
            "snakemake tool (execute=True to dispatch, or execute=False for a dry-run)."
        }
    return await _run_exec(deps, exec_config, ["/bin/sh", "-c", command], root)


def _check_scope(
    target: Path, root: Path, scope: tuple[str, ...], *, kind: Literal["read", "write"]
) -> None:
    """Reject `target` outside a subagent's scope. Empty scope is unrestricted.

    `target` is already resolved (by `_safe_path` or `_safe_write_path`); this
    is the one place that relativizes it against `root` for the scope check,
    instead of each call site repeating the expression.
    """
    if not scope:
        return
    path = target.relative_to(root.resolve()).as_posix()
    prefixes = tuple(p.rstrip("/") for p in scope)
    if any(path == prefix or path.startswith(f"{prefix}/") for prefix in prefixes):
        return
    granted = ", ".join(f"{prefix}/" for prefix in prefixes)
    msg = f"Path {path!r} is outside this subagent's {kind} scope (granted: {granted})."
    raise ModelRetry(msg)


async def read_file_impl(
    deps: TurnDeps, path: str, *, scope: tuple[str, ...] = ()
) -> str:
    """Read a project-dir file, capped at the configured output size.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted.
    """
    exec_config, root = _require_project_dir(deps)
    target = _safe_path(root, path)
    _check_scope(target, root, scope, kind="read")
    cap = exec_config.output_cap
    try:
        # read one byte past the cap so a huge artifact never goes fully resident
        with open_verified(target) as handle:
            data = handle.read(cap + 1)
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


def _write_target(root: Path, path: str, app_prefix: str | None) -> Path:
    """The resolved write target: a visible path (`safe_write_path` refuses
    dot-prefixed segments and never writes through a link), or, for the one
    caller that owns an app-state directory, a path under `app_prefix`."""
    if app_prefix is not None and path.startswith(app_prefix):
        target = _safe_path(root, path)
        if target.is_relative_to((root / app_prefix).resolve()):
            return target
    return _safe_write_path(root, path)


async def _write_through_executor(
    deps: TurnDeps, root: Path, target: Path, content: str
) -> None:
    """The one write path both write tools share, handing the resolved target
    to the executor, which owns where (and whether) it lands.

    Under the microVM runtime this means through the VM and its mount table.
    A refusal comes back as a `ModelRetry` naming the path, so the model
    picks a different path instead of retrying blindly.
    """
    rel = target.relative_to(root.resolve()).as_posix()  # noqa: ASYNC240 single cheap local-FS resolve
    try:
        await deps.executor.write_text(rel, content, root)
    except ExecutorError as e:
        raise ModelRetry(e.detail) from e


async def write_file_impl(
    deps: TurnDeps,
    path: str,
    content: str,
    *,
    scope: tuple[str, ...] = (),
    app_prefix: str | None = None,
) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted. Dot-prefixed paths are refused, except under
    `app_prefix` (the results analyst's `.pypsa-app/charts/`).
    """
    _, root = _require_project_dir(deps)
    target = _write_target(root, path, app_prefix)
    _check_scope(target, root, scope, kind="write")
    data = content.encode()
    if app_prefix is not None and path.startswith(app_prefix):
        # ponytail: bridge, the app-state dir is a throwaway shadow in a microVM,
        # so this one caller still writes on the host. See the dev merge's open
        # design conflicts.
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    else:
        await _write_through_executor(deps, root, target, content)
    return {"path": path, "bytes_written": len(data)}


async def edit_file_impl(
    deps: TurnDeps,
    path: str,
    old_string: str,
    new_string: str,
    *,
    scope: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted. Dot-prefixed paths are refused.
    """
    _, root = _require_project_dir(deps)
    target = _safe_write_path(root, path)
    _check_scope(target, root, scope, kind="write")
    try:
        with open_verified(target) as handle:
            content = handle.read().decode()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if count > 1:
        msg = f"old_string is not unique in {path} ({count} matches), add more context"
        raise ModelRetry(msg)
    await _write_through_executor(
        deps, root, target, content.replace(old_string, new_string)
    )
    return {"path": path, "replacements": 1}


async def promote_network_impl(
    deps: TurnDeps, path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file into a project network through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/promote",
            headers=_headers(deps),
            json={"path": path, "run_id": run_id},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not promote the network: {e}"}
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


async def fetch_assumptions_catalogue(
    deps: TurnDeps, horizons: list[int] | None
) -> dict[str, Any]:
    """The cost rows a plan may name for the horizons, and the app's default
    plan: what the assumptions planner chooses from."""
    _require_project_dir(deps)
    params = {"horizons": horizons} if horizons else None
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/figures/assumptions/catalogue",
            headers=_headers(deps),
            params=params,
        )
    except httpx.HTTPError as e:
        msg = f"Could not read the assumptions catalogue: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)


async def show_assumptions_impl(
    deps: TurnDeps,
    technologies: list[str] | None,
    horizons: list[int] | None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ask the app to draw the techno-economic sign-off chart for this session.

    The app reads the workflow's cost data, applies the cost config and
    stores the figure; the result carries the figure reference the chat
    shows plus the numbers per horizon and technology. A `plan` (the
    assumptions planner's) travels only when there is one.
    """
    _require_project_dir(deps)
    body: dict[str, Any] = {"technologies": technologies, "horizons": horizons}
    if plan is not None:
        body["plan"] = plan
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/figures/assumptions",
            headers=_headers(deps),
            json=body,
        )
    except httpx.HTTPError as e:
        msg = f"Could not draw the assumptions chart: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)


async def draw_figure_impl(  # noqa: PLR0913
    deps: TurnDeps,
    *,
    kind: str,
    data: dict[str, Any],
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
    regions_file: str | None = None,
) -> dict[str, Any]:
    """Have the app draw a standard chart from numbers, returning its bundle.

    The figure template on the back-channel owns the layout; a refused
    payload comes back as a retry carrying what to fix. The chart lands as a
    project figure bundle under the anchor `name`, and the result carries
    its `::figure` directive; `figure_id` names a bundle of this project to
    replace in place. Only a `regions_file` needs the checkout (the app
    reads it from there), so a draw from numbers works without an exec
    config, the network analyst's case.
    """
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    if regions_file is not None:
        _require_project_dir(deps)
    body: dict[str, Any] = {
        "kind": kind,
        "data": data,
        "name": name,
        "title": title,
        "caption": caption,
    }
    if figure_id is not None:
        body["figure_id"] = figure_id
    if regions_file is not None:
        body["regions_file"] = regions_file
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/project-figures/draw",
            headers=_headers(deps),
            json=body,
        )
    except httpx.HTTPError as e:
        msg = f"Could not draw the figure: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)


# A network is built from its record in-process on the first statistics or
# figure call; a pypsa-eur record can take longer than the turn client's
# default timeout, so the two network calls carry their own.
_NETWORK_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


async def list_networks_impl(deps: TurnDeps) -> list[dict[str, Any]]:
    """The project's networks with their ids, names, solved flags and shape."""
    response = await deps.http.get(
        f"{deps.app_base_url}/api/v1/agent/networks", headers=_headers(deps)
    )
    response.raise_for_status()
    return json_list(response)


async def network_statistics_impl(
    deps: TurnDeps, network_ids: list[str], specs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Run pypsa statistics over project networks through the app.

    `specs` are `{key, statistic, parameters, resample}` entries; the app
    answers per key with the serialized frame or an error. A transport or
    request failure comes back as `{"error": ...}`.
    """
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/statistics",
            headers=_headers(deps),
            json={"network_ids": network_ids, "specs": specs},
            timeout=_NETWORK_TIMEOUT,
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not compute the statistics: {e}"}
    if not response.is_success:
        return {"error": _back_channel_error(response)}
    return json_dict(response)


async def draw_network_comparison_impl(  # noqa: PLR0913
    deps: TurnDeps,
    network_ids: list[str],
    *,
    kind: str,
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
    bus_carrier: str | None = None,
    quantity: str = "installed",
) -> dict[str, Any]:
    """Have the app draw one chart over several networks, the first the reference.

    Same contract as `draw_network_figure_impl`: the app computes the numbers
    and lays the chart out; the result carries the bundle reference, the
    networks it lined up and the `summary` with each network's total and its
    delta against the reference. A refused draw comes back as a retry.
    """
    body: dict[str, Any] = {
        "network_ids": network_ids,
        "kind": kind,
        "name": name,
        "title": title,
        "caption": caption,
        "quantity": quantity,
    }
    if figure_id is not None:
        body["figure_id"] = figure_id
    if bus_carrier is not None:
        body["bus_carrier"] = bus_carrier
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/figures/compare",
            headers=_headers(deps),
            json=body,
            timeout=_NETWORK_TIMEOUT,
        )
    except httpx.HTTPError as e:
        msg = f"Could not draw the comparison: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)


async def draw_network_figure_impl(  # noqa: PLR0913
    deps: TurnDeps,
    network_id: str,
    *,
    kind: str,
    name: str,
    title: str,
    caption: str = "",
    figure_id: str | None = None,
    bus_carrier: str | None = None,
    quantity: str = "installed",
    resample: str | None = None,
) -> dict[str, Any]:
    """Have the app draw one of its standard network figures from the record.

    The app computes the numbers and lays the chart out; the result carries
    the bundle reference (its id and `::figure` directive) plus the
    `summary` the analyst quotes from. A refused draw comes back as a retry
    carrying what to fix.
    """
    body: dict[str, Any] = {
        "kind": kind,
        "name": name,
        "title": title,
        "caption": caption,
        "quantity": quantity,
    }
    if figure_id is not None:
        body["figure_id"] = figure_id
    if bus_carrier is not None:
        body["bus_carrier"] = bus_carrier
    if resample is not None:
        body["resample"] = resample
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/{network_id}/figures",
            headers=_headers(deps),
            json=body,
            timeout=_NETWORK_TIMEOUT,
        )
    except httpx.HTTPError as e:
        msg = f"Could not draw the network figure: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)
