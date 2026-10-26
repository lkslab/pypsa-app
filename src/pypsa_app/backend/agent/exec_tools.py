"""The exec tools' implementations, shared by the assistant and its subagents.

They live apart from `agent.tools` so a subagent can call them without a cycle.
None of them writes the workflow checkout: every command runs with the
workdir mounted read-only, a dry run takes its config changes as an overlay
file staged beside the command, and a run's inputs change only through the
bundle.
"""

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import live_run_or_error
from pypsa_app.backend.agent.project_dir import (
    require_project_dir as _require_project_dir,
)
from pypsa_app.backend.agent.project_dir import safe_read_path as _safe_read_path
from pypsa_app.backend.process.pixi import PixiNotFoundError, resolve_pixi
from pypsa_app.backend.services.agent import turn_actions
from runner.percall.executor import ExecResult, ExecutorError, JobClass, stage_path
from runner.percall.files import open_verified as _open_verified
from runner.percall.models import ExecConfig
from runner.snakemake_args import SnakemakeArgsError, parse, parse_client_args, render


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

    `timeout` defaults to the tool-call timeout. The checkout is mounted
    read-only for every call, live run or not: a tool never changes a run's
    inputs, the bundle does.
    """
    # A live-run lookup failure still stops the call: the app could not say
    # whether the workdir is busy.
    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    assert deps.project is not None  # noqa: S101 _require_project_dir guarantees it
    # Read-only wherever the executor can confine it; the local one refuses a
    # read-only call outright, so there it follows the live run alone.
    policy = deps.project.policy(
        workdir_readonly=live is not None or deps.executor.shadows_app_dir
    )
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
                deps.registry,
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


def _nest(overrides: Mapping[str, Any]) -> dict[Any, Any]:
    """`{"a.b.2050": 1}` as `{"a": {"b": {2050: 1}}}`; digit-only segments
    become ints, the way pypsa-eur keys its per-year maps."""
    nested: dict[Any, Any] = {}
    for dotted, value in overrides.items():
        node = nested
        *parents, leaf = (
            int(part) if part.isdigit() else part for part in dotted.split(".")
        )
        for part in parents:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                msg = f"override {dotted!r} descends into a non-mapping value"
                raise ModelRetry(msg)
        node[leaf] = value
    return nested


def config_overlay(overrides: Mapping[str, Any]) -> str:
    """The YAML a dry run reads after the run's own configfile, carrying
    `overrides` (dotted keys to values) with their types intact: snakemake's
    `--config` would stringify a nested value, a later `--configfile` does not."""
    return yaml.safe_dump(_nest(overrides), sort_keys=False)


async def snakemake_impl(  # noqa: PLR0913 one tool, every snakemake surface
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    *,
    execute: bool = False,
    backend: str | None = None,
    overrides: Mapping[str, Any] | None = None,
    trusted: bool = False,
    stage: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake locally, or dispatch a real run through the app.

    A dry run always executes locally, so it ignores ``backend``. With
    ``overrides`` it stages a config overlay and passes it as a second
    ``--configfile`` after the run's own, so a config fix is validated
    without the checkout changing. ``stage`` adds more staged files (a
    submission's own, when the executor shadows the app dir).

    ``extra_args`` is validated on both paths, but only a dry run renders it;
    ``trusted`` skips the client-arg refusals for args the app itself composed
    (a submission's profile flags).
    """
    try:
        parsed = (parse if trusted else parse_client_args)(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    if not execute:
        exec_config, root = await _require_project_dir(deps)
        staged: dict[str, str] = dict(stage or {})
        configfiles = [configfile] if configfile else []
        if overrides:
            overlay = stage_path(".yaml")
            staged[overlay] = config_overlay(overrides)
            configfiles.append(overlay)
        # -n is prepended so a dry-run call can never become a real run. Targets
        # join the positionals in one "--" group, clear of any preceding nargs flag.
        parsed = replace(parsed, positionals=(*parsed.positionals, *(targets or ())))
        # A host subprocess needs the binary found here; an executor that
        # shadows the app dir brings its own PATH.
        pixi = exec_config.pixi_path
        if not deps.executor.shadows_app_dir:
            try:
                pixi = resolve_pixi(pixi)
            except PixiNotFoundError as e:
                return {"error": str(e)}
        argv = (
            [pixi, "run", "snakemake", "-n"]
            + (["--configfile", *configfiles] if configfiles else [])
            + render(parsed)
        )
        return await _run_exec(
            deps,
            exec_config,
            argv,
            root,
            timeout=exec_config.dryrun_timeout,
            job="dryrun",
            stage=staged or None,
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
        cancelled = await calls.call(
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
