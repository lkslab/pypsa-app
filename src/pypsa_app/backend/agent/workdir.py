"""What the workdir and run tools do, behind the agents that call them.

The consultant keeps only the workflow tools (materialize the checkout,
read a file) and the one that hands a run's chart to the app (attach a
figure); the results analyst runs its scripts and writes its charts from
here, the diagnostician runs the shell and the dry run. One module so every
agent calls the same code and the executor seam is crossed in one place.
The workflow checkout is read-only to every tool: commands run with it
mounted read-only and the one write tool lands under the app dir, so a
run's inputs change only through the bundle.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import live_run_or_error
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext, ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions, workdir_actions
from pypsa_app.backend.services.projects.workflow import workflow_status
from runner.percall.executor import ExecResult, ExecutorError, JobClass, stage_path
from runner.percall.files import open_verified
from runner.percall.models import ExecConfig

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

    `timeout` defaults to the tool-call timeout. The checkout is mounted
    read-only for every call, live run or not.
    """
    # A live-run lookup failure still stops the call: the app could not say
    # whether the workdir is busy.
    live = await live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    assert deps.project is not None  # noqa: S101 _require_project_dir guarantees it
    try:
        result = await deps.executor.run(
            argv,
            root,
            timeout if timeout is not None else exec_config.timeout,
            exec_config.output_cap,
            job=job,
            stage=stage,
            policy=deps.project.policy(
                # See exec_tools._run_exec: the local executor refuses read-only.
                workdir_readonly=live is not None or deps.executor.shadows_app_dir
            ),
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


async def clone_workflow_impl(
    deps: TurnDeps,
    url: str | None = None,
    ref: str | None = None,
    *,
    model: str | None = None,
) -> dict[str, Any]:
    """Clone the project's workflow in the background.

    `model` names a catalog entry, `url` a git URL; neither means the app's
    default. The clone lands as a task the app arms a monitor on. The turn
    carries on, only the checkout gate (`workflow_not_ready`) halts on it.
    """
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    workflow = model or url
    try:
        cloned = await calls.acall(
            deps,
            lambda db, access: turn_actions.clone_session_workflow(
                db, access, calls.session_of(db, deps), workflow=workflow, ref=ref
            ),
            action="clone_workflow",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_READY:
            return {"status": "ready"}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    body = cloned.model_dump(mode="json")
    # The turn's monitor snapshot predates this dispatch, so record the
    # armed monitor here for the checkout gate to halt on within the turn.
    if deps.monitors is None:
        deps.monitors = MonitorContext()
    deps.monitors.armed.append(
        ArmedMonitor(
            id=str(body["monitor_id"]),
            kind="task",
            subject_id=str(body["task_id"]),
            name=turn_actions.WORKFLOW_CLONE_TASK_NAME,
            started_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return body


async def list_workflow_configs_impl(deps: TurnDeps) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda _db, access: workdir_actions.workflow_configs(access),
            action="list_workflow_configs",
            write=False,
        ),
    )


async def workflow_status_impl(deps: TurnDeps) -> dict[str, Any]:
    """The project's clone status: cloning, ready, failed or absent."""
    try:
        status = await calls.acall(
            deps,
            lambda db, access: workflow_status(db, access.project),
            action="workflow_status",
            write=False,
        )
    except CallError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    result: dict[str, Any] = {"status": status.status}
    if status.error:
        result["error"] = status.error
    return result


async def write_session_file_impl(
    deps: TurnDeps, path: str, content: str
) -> dict[str, Any]:
    """Write a session file, the source of a bundle `data` change. The path
    is session-relative, as the change's `source` names it."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda _db, access: workdir_actions.write_file(
                access, deps.session_id, path, content
            ),
            action="write_session_file",
        ),
    )


async def read_session_file_impl(deps: TurnDeps, path: str) -> str:
    """A session file's text, or the error naming why not."""
    try:
        read = await calls.call(
            deps,
            lambda _db, access: workdir_actions.read_file(
                access, deps.session_id, path
            ),
            action="read_session_file",
            write=False,
        )
    except CallError as e:
        return str(e)
    return read.content


# A run past one of these never moves again, so a monitor watching it has
# either already fired or never will.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


async def get_run_status_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Fetch a dispatched run's status from the app's records.

    A non-terminal status on a run `deps.monitors` already watches halts the
    turn instead of returning, so the model never polls a monitored run
    itself. A non-terminal status on an unmonitored run adds a hint to call
    `monitor` instead of halting, since nothing is watching it yet.
    """
    try:
        view = await calls.call(
            deps,
            lambda db, access: turn_actions.session_run_view(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
                log_lines=0,
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = view.model_dump(mode="json")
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
    """Arm an explicit watch over a run or task."""
    try:
        subject = calls.uuid_arg(subject_id, "subject_id")
        armed = await calls.call(
            deps,
            lambda db, access: turn_actions.arm_session_monitor(
                db,
                access,
                calls.session_of(db, deps),
                subject_id=subject,
                timeout=timeout,
            ),
            action="monitor",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = armed.model_dump(mode="json")
    halt_turn(deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
    return body


async def query_network_impl(deps: TurnDeps, path: str, sql: str) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record.

    A refused query is a `ModelRetry` naming the app's detail (an unknown
    view name comes back listing the views), so a model exploring the schema
    gets another go within the tool's retry budget.
    """
    try:
        result = await calls.call(
            deps,
            lambda _db, access: workdir_actions.query_network(access, path, sql),
            action="query_network",
            write=False,
        )
    except CallError as e:
        raise ModelRetry(str(e)) from e
    return result.model_dump(mode="json")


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


async def write_file_impl(
    deps: TurnDeps, path: str, content: str, *, app_prefix: str
) -> dict[str, Any]:
    """Write a file under `app_prefix`, the one app-state directory the
    calling agent owns (the results analyst's `.pypsa-app/charts/`), creating
    parent directories inside it.

    Any other path is refused: the workflow checkout is read-only to every
    tool, and a run's inputs change only through bundle.yaml.
    """
    _, root = _require_project_dir(deps)
    target = _safe_path(root, path)
    if not path.startswith(app_prefix) or not target.is_relative_to(
        (root / app_prefix).resolve()
    ):
        msg = (
            f"Path {path!r} is not under {app_prefix}: the workflow checkout is "
            "read-only for tools, a run's inputs change through bundle.yaml"
        )
        raise ModelRetry(msg)
    data = content.encode()
    # ponytail: bridge, the app-state dir is a throwaway shadow in a microVM,
    # so this one caller still writes on the host. See the dev merge's open
    # design conflicts.
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"path": path, "bytes_written": len(data)}


async def list_networks_impl(deps: TurnDeps) -> list[dict[str, Any]]:
    """The project's networks with their record paths, names, solved flags
    and shape. A failed listing raises `CallError`."""
    listed = await calls.call(
        deps,
        lambda _db, access: workdir_actions.list_networks(access),
        action="list_networks",
        write=False,
    )
    return [entry.model_dump(mode="json") for entry in listed]


async def network_statistics_impl(
    deps: TurnDeps, paths: list[str], specs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Run pypsa statistics over project networks.

    `specs` are `{key, statistic, parameters, resample}` entries; the app
    answers per key with the serialized frame or an error. A refused request
    comes back as `{"error": ...}`. A network is built from its record on the
    first call, which can take minutes for a pypsa-eur record.
    """
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda _db, access: workdir_actions.network_statistics(
                access, paths, specs
            ),
            action="network_statistics",
            write=False,
        ),
    )
