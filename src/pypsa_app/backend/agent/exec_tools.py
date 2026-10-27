"""The exec tools' implementations, shared by the assistant and its subagents.

They live apart from `agent.tools` so a subagent can call them without a cycle.
"""

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import LiveRun, live_run_or_error
from pypsa_app.backend.agent.project_dir import (
    require_project_dir as _require_project_dir,
)
from pypsa_app.backend.agent.project_dir import safe_read_path as _safe_read_path
from pypsa_app.backend.agent.project_dir import safe_write_path as _safe_write_path
from pypsa_app.backend.services.agent import turn_actions
from runner.errors import ExecutorError
from runner.percall.executor import ExecResult, JobClass, stage_path
from runner.percall.files import open_verified as _open_verified
from runner.percall.models import ExecConfig
from runner.snakemake_args import SnakemakeArgsError, parse_client_args, render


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

    `timeout` defaults to the tool-call timeout.
    """
    # Mode is fixed at queue time, a run dispatched during the wait does not flip it.
    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    assert deps.project is not None  # noqa: S101 _require_project_dir guarantees it
    policy = deps.project.policy(workdir_readonly=live is not None)
    try:
        result = await deps.executor.run(
            argv,
            root,
            timeout if timeout is not None else exec_config.timeout,
            exec_config.output_cap,
            job=job,
            stage=stage,
            policy=policy,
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
            deps.executor.pixi,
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
    """Run a Python script, staged through the executor into the project dir.

    Nothing is written by this process.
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
    target = _safe_read_path(root, path)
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
    deps: TurnDeps, root: Path, target: Path, content: str, live: LiveRun | None
) -> None:
    """The one write path both write tools share, through the executor.

    A refusal comes back as a `ModelRetry` so the model picks a different path.
    """
    rel = target.relative_to(root.resolve()).as_posix()  # noqa: ASYNC240 single cheap local-FS resolve
    assert deps.project is not None  # noqa: S101 _require_project_dir guarantees it
    policy = deps.project.policy(workdir_readonly=live is not None)
    try:
        await deps.executor.write_text(rel, content, root, policy=policy)
    except ExecutorError as e:
        raise ModelRetry(e.detail) from e


async def _live_run_refusal(
    deps: TurnDeps,
) -> tuple[LiveRun | None, dict[str, Any] | None]:
    """The live run and an error result when one is live, which a write would race."""
    run = await live_run_or_error(deps)
    if isinstance(run, dict):
        return None, run
    if run is None:
        return None, None
    label = f"{run.name} ({run.run_id})" if run.name else run.run_id
    head = f"Run {label} is {run.status}, so project files cannot be changed now: "
    if run.cancellable:
        tail = f"call cancel_run({run.run_id}) first or wait for it to finish."
    else:
        tail = (
            "the assistant cannot cancel it; ask the user to cancel it from "
            "the run page or wait."
        )
    return run, {"error": head + tail}


async def write_file_impl(deps: TurnDeps, path: str, content: str) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it."""
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    live, refusal = await _live_run_refusal(deps)
    if refusal:
        return refusal
    await _write_through_executor(deps, root, target, content, live)
    return {"path": path, "bytes_written": len(content.encode())}


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    live, refusal = await _live_run_refusal(deps)
    if refusal:
        return refusal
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
        deps, root, target, content.replace(old_string, new_string), live
    )
    return {"path": path, "replacements": 1}
