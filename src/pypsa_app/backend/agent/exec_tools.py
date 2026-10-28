"""The exec tools' implementations, shared by the assistant and its subagents.

They live apart from `agent.tools` so a subagent can call them without a cycle.
"""

import re
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import live_run_or_error
from pypsa_app.backend.agent.project_dir import (
    require_project_dir as _require_project_dir,
)
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.projects.workdir import (
    read_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.utils.uploads import max_upload_bytes
from runner.calls.call import Call, ExecResult, JobClass, collect
from runner.calls.executor import Executor
from runner.errors import ExecutorError
from runner.snakemake_args import SnakemakeArgsError, parse_client_args, render


def _executor(deps: TurnDeps) -> Executor:
    """The turn's executor, set once `require_project_dir` has passed."""
    assert deps.executor is not None  # noqa: S101 require_project_dir guarantees it
    return deps.executor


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
    stdin: str | None = None,
) -> dict[str, Any]:
    """Run one exec-tool command, reporting an `ExecutorError` as `{"error": ...}`.

    `timeout` defaults to the tool-call timeout.
    """
    # Mode is fixed at queue time, a run dispatched during the wait does not flip it.
    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    assert deps.project is not None  # noqa: S101 _require_project_dir guarantees it
    policy = deps.project.policy(workdir_readonly=live is not None)
    try:
        result = await collect(
            _executor(deps),
            Call(
                argv=argv,
                cwd=root,
                timeout=timeout if timeout is not None else exec_config.timeout,
                output_cap=exec_config.output_cap,
                job=job,
                stdin=stdin,
                policy=policy,
            ),
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


async def _dispatch_run(
    deps: TurnDeps,
    configfile: str | None,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Dispatch a run in the session's project and halt on the monitor it arms."""
    try:
        created = await calls.acall(
            deps,
            lambda db, access: turn_actions.start_session_run(
                db,
                access,
                calls.session_of(db, deps),
                configfile=configfile or "",
                targets=targets,
                snakemake_args=extra_args,
                pull=None,
                backend=backend,
            ),
            action="run",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = created.model_dump(mode="json")
    halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


async def snakemake_impl(
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    *,
    execute: bool = False,
    backend: str | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake locally, or dispatch a real run through the app.

    A dry run always executes locally, so it ignores ``backend``.

    ``extra_args`` is validated on both paths, but only a dry run renders it.
    """
    try:
        parsed = parse_client_args(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    if not execute:
        exec_config, root = await _require_project_dir(deps)
        # -n is prepended so a dry-run call can never become a real run. Targets
        # join the positionals in one "--" group, clear of any preceding nargs flag.
        parsed = replace(parsed, positionals=(*parsed.positionals, *(targets or ())))
        try:
            ref = await deps.envs.ensure_env(str(root))
        except ExecutorError as e:
            return {"error": e.detail}
        argv = [
            _executor(deps).pixi,
            "run",
            "--manifest-path",
            ref.manifest_path,
            "--no-install",
            "snakemake",
            "-n",
            *(["--configfile", configfile] if configfile else []),
            *render(parsed),
        ]
        return await _run_exec(
            deps,
            exec_config,
            argv,
            root,
            timeout=exec_config.dryrun_timeout,
            job="dryrun",
        )
    return await _dispatch_run(
        deps,
        configfile=configfile,
        targets=targets,
        extra_args=extra_args,
        backend=backend,
    )


# A run past one of these never moves again.
TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


async def cancel_run_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Cancel a run this session dispatched. Never halts the turn."""
    try:
        cancelled = await calls.acall(
            deps,
            lambda db, access: turn_actions.cancel_session_run_action(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="cancel_run",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return cancelled.model_dump(mode="json")


async def get_run_status_impl(
    deps: TurnDeps,
    run_id: str,
    *,
    log_lines: int = 0,
    passive: bool = False,
) -> dict[str, Any]:
    """Fetch a dispatched run's status from the app's records.

    A non-terminal status on a monitored run gets one free read per turn, then
    halts the turn, so the model never polls it.
    `passive` (a subagent's read) never halts.
    """
    try:
        view = await calls.call(
            deps,
            lambda db, access: turn_actions.session_run_view(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
                log_lines=log_lines,
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = view.model_dump(mode="json")
    if body.get("status") not in TERMINAL_RUN_STATUSES:
        if passive:
            body["hint"] = "the run has not finished, nothing to diagnose yet"
            return body
        server_run_id = body.get("run_id", run_id)
        armed = deps.monitors.armed if deps.monitors is not None else []
        monitor = next(
            (m for m in armed if m.kind == "run" and m.subject_id == server_run_id),
            None,
        )
        if monitor is None:
            body["hint"] = f"call monitor({server_run_id}) to be woken when it settles"
        elif server_run_id in deps.run_reads:
            halt_turn(deps, f"monitor {monitor.id} armed on run {monitor.name}")
        else:
            deps.run_reads.add(server_run_id)
            body["hint"] = (
                "the run is still going; act on this now, "
                "a second read of it ends the turn"
            )
    return body


async def run_config_impl(
    deps: TurnDeps, configfile: str, backend: str | None = None
) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen config, run-and-view only."""
    return await _dispatch_run(deps, configfile=configfile, backend=backend)


async def run_python_impl(deps: TurnDeps, script: str) -> dict[str, Any]:
    """Run a Python script fed to `python -` on stdin, writing nothing to disk."""
    exec_config, root = await _require_project_dir(deps)
    return await _run_exec(
        deps, exec_config, [exec_config.python, "-"], root, stdin=script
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


async def _read(deps: TurnDeps, path: str, limit: int) -> bytes:
    """A visible project file's first `limit` bytes, a refusal as a `ModelRetry`."""
    try:
        return await calls.call(
            deps,
            lambda _db, access: read_workdir_file(access.project, path, limit),
            action="read_file",
            write=False,
        )
    except CallRefusal as e:
        raise ModelRetry(e.detail) from e
    except CallError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e


def _refuse_hidden(path: str) -> None:
    """A `ModelRetry` for a dot-prefixed segment, which writes never reach."""
    if any(part.startswith(".") and part != ".." for part in PurePosixPath(path).parts):
        msg = (
            f"{path!r} is hidden and not writable (dot-prefixed path segments "
            "are refused), pick a visible path"
        )
        raise ModelRetry(msg)


async def _write(deps: TurnDeps, path: str, content: str, action: str) -> str | None:
    """Write through the workdir service: None on success, else the live-run error.

    Any other refusal is a `ModelRetry`, so the model picks a different path.
    """
    try:
        await calls.call(
            deps,
            lambda db, access: write_workdir_file(db, access, path, content),
            action=action,
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_NOT_READY:
            raise ModelRetry((await calls.workflow_not_ready(deps))["error"]) from e
        run_id = e.body.get("run_id")
        if run_id is None:
            raise ModelRetry(e.detail) from e
        return (
            f"{e.detail}. Call cancel_run({run_id}) if this session dispatched it, "
            "otherwise ask the user to cancel it from the run page or wait."
        )
    return None


async def read_file_impl(deps: TurnDeps, path: str) -> str:
    """Read a project-dir file, capped at the configured output size."""
    exec_config, _ = await _require_project_dir(deps)
    cap = exec_config.output_cap
    # read one byte past the cap so a huge artifact never goes fully resident
    data = await _read(deps, path, cap + 1)
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


async def write_file_impl(deps: TurnDeps, path: str, content: str) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it."""
    await _require_project_dir(deps)
    _refuse_hidden(path)
    if error := await _write(deps, path, content, "write_file"):
        return {"error": error}
    return {"path": path, "bytes_written": len(content.encode())}


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    await _require_project_dir(deps)
    _refuse_hidden(path)
    limit = max_upload_bytes()
    data = await _read(deps, path, limit + 1)
    if len(data) > limit:
        msg = f"{path} is too large to edit, use write_file or a script"
        raise ModelRetry(msg)
    try:
        content = data.decode()
    except UnicodeDecodeError as err:
        msg = f"{path} is not UTF-8 text, use write_file or a script"
        raise ModelRetry(msg) from err
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if count > 1:
        msg = f"old_string is not unique in {path} ({count} matches), add more context"
        raise ModelRetry(msg)
    if error := await _write(
        deps, path, content.replace(old_string, new_string), "edit_file"
    ):
        return {"error": error}
    return {"path": path, "replacements": 1}
