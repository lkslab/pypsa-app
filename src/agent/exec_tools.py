"""The exec tools' implementations, shared by the assistant and its subagents.

These run commands, read and write files, dispatch runs and read a run's
status through the turn's executor and back channel. They live apart from
`agent.tools` so a subagent (which `agent.tools` verifies at import) can call
them without importing `agent.tools` back.
"""

import re
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from pydantic_ai import ModelRetry

from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict
from agent.deps import headers as _headers
from agent.executor import ExecResult, ExecutorError, JobClass, stage_path
from agent.project_dir import WORKFLOW_NOT_READY_DETAIL as _WORKFLOW_NOT_READY_DETAIL
from agent.project_dir import open_verified as _open_verified
from agent.project_dir import require_project_dir as _require_project_dir
from agent.project_dir import safe_path as _safe_path
from agent.project_dir import safe_write_path as _safe_write_path
from agent.project_dir import workflow_not_ready
from agent.schemas import ExecConfig

_back_channel_error = back_channel_error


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
    its own (`exec_config.dryrun_timeout`) instead. The project's network
    records (if any) are mounted read-only for every call, so a script can
    read them without the model ever building a `pypsa.Network` itself.
    """
    readonly_paths = deps.project.record_paths() if deps.project is not None else []
    try:
        result = await deps.executor.run(
            argv,
            root,
            timeout if timeout is not None else exec_config.timeout,
            exec_config.output_cap,
            job=job,
            readonly_paths=readonly_paths,
            stage=stage,
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


async def _dispatch_run(
    deps: TurnDeps,
    configfile: str | None,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """POST a run dispatch through the app's back channel.

    Shared by `snakemake_impl`'s execute branch and `run_config_impl`, the
    two tools that actually dispatch a run rather than just dry-run or
    inspect one.
    """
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
        halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
        return body
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and detail == _WORKFLOW_NOT_READY_DETAIL
    ):
        return await workflow_not_ready(deps)
    return {"error": detail}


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
        exec_config, root = await _require_project_dir(deps)
        # -n is owned by the tool and prepended, so a bare no-dry-run call is
        # impossible. Run through pixi so the dry-run resolves the project's
        # own pixi.lock environment.
        argv = (
            ["pixi", "run", "snakemake", "-n"]
            + (["--configfile", configfile] if configfile else [])
            + (extra_args or [])
            + (targets or [])
        )
        return await _run_exec(
            deps,
            exec_config,
            argv,
            root,
            timeout=exec_config.dryrun_timeout,
            job="dryrun",
        )
    return await _dispatch_run(
        deps, configfile=configfile, targets=targets, extra_args=extra_args
    )


# A run past one of these never moves again, so a monitor watching it has
# either already fired or never will.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


async def get_run_status_impl(
    deps: TurnDeps, run_id: str, *, passive: bool = False
) -> dict[str, Any]:
    """Fetch a dispatched run's status through the app.

    A non-terminal status on a run `deps.monitors` already watches halts the
    turn instead of returning, so the model never polls a monitored run
    itself. A non-terminal status on an unmonitored run adds a hint to call
    `monitor` instead of halting, since nothing is watching it yet. `passive`
    (a subagent's read) never halts the turn and only notes the run is not
    terminal yet.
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
        if passive:
            body["hint"] = "the run has not finished, nothing to diagnose yet"
            return body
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


async def run_config_impl(deps: TurnDeps, configfile: str) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen config through the app, run-and-view only."""
    return await _dispatch_run(deps, configfile=configfile)


async def run_python_impl(deps: TurnDeps, script: str) -> dict[str, Any]:
    """Run a Python script, staged through the executor into the project dir.

    Nothing is written by this process. Under the microVM runtime the script
    lands in the guest's throwaway `.pypsa-app` shadow, under the local
    backing the executor removes its temp file after the call.
    """
    exec_config, root = await _require_project_dir(deps)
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
    exec_config, root = await _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. Use the "
            "snakemake tool (execute=True to dispatch, or execute=False for a dry-run)."
        }
    return await _run_exec(deps, exec_config, ["/bin/sh", "-c", command], root)


async def read_file_impl(deps: TurnDeps, path: str) -> str:
    """Read a project-dir file, capped at the configured output size."""
    exec_config, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    cap = exec_config.output_cap
    try:
        # read one byte past the cap so a huge artifact never goes fully resident
        with _open_verified(target) as handle:
            data = handle.read(cap + 1)
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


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


async def write_file_impl(deps: TurnDeps, path: str, content: str) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it."""
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    await _write_through_executor(deps, root, target, content)
    return {"path": path, "bytes_written": len(content.encode())}


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    try:
        with _open_verified(target) as handle:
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
