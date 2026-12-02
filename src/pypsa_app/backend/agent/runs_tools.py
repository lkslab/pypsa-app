"""The runs family: dispatching, watching, cancelling and cloning, no exec needed."""

from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.monitors import WORKFLOW_CLONE_NAME
from pypsa_app.backend.services.agent.turn_sink import MonitorsChanged
from runner.snakemake_args import SnakemakeArgsError, parse_client_args

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="runs")


def available(deps: TurnDeps) -> bool:
    """The run tools show on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


# A run past one of these never moves again.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


def _compare_section(db: Any, access: Any, run_id: str) -> dict[str, Any]:
    members, board = boards.compare_view(db, access, run_id)
    return {
        "members": [
            {"id": m.id, "label": m.label, "scenario": m.scenario, "horizon": m.horizon}
            for m in members
        ],
        "board": [{"entry_id": f.entry_id, "title": f.title} for f in board.figures],
    }


async def get_run_status_impl(
    deps: TurnDeps,
    run_id: str,
    *,
    log_lines: int = 0,
    job: int | None = None,
    passive: bool = False,
) -> dict[str, Any]:
    """Fetch a dispatched run's status from the app's records.

    A non-terminal status on a monitored run gets one free read per turn, then
    halts the turn. `passive` (a subagent's read) never halts.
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
                job=job,
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = view.model_dump(mode="json")
    try:
        board = await calls.call(
            deps,
            lambda db, access: boards.board(
                db, access, "run", str(calls.uuid_arg(run_id, "run_id"))
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body["board"] = [
        {"entry_id": f.entry_id, "title": f.title, "origin": f.origin}
        for f in board.figures
    ]
    if body.get("status") in _TERMINAL_RUN_STATUSES:
        try:
            body["compare"] = await calls.call(
                deps,
                lambda db, access: _compare_section(
                    db, access, str(calls.uuid_arg(run_id, "run_id"))
                ),
                action="get_run_status",
                write=False,
            )
        except CallError as e:
            return await calls.error_result(deps, e)
    else:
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


@effects.tool(toolset, touches=frozenset({"workflow", "session"}))
async def clone_workflow(
    ctx: RunContext[TurnDeps],
    model: str | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone a workflow into the project directory.

    Pass model for a registry model id, or url for an http(s) git URL, never both.
    Omit both for the project's own model, or the default model on a project that
    has none yet. ref overrides the checkout's branch or commit. The first clone may
    change the project's model; after that it is fixed and a different one is refused.
    """
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    workflow = model or url
    try:
        cloned = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.clone_session_workflow(
                db, access, calls.session_of(db, ctx.deps), workflow=workflow, ref=ref
            ),
            action="clone_workflow",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_READY:
            return {"status": "ready"}
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    body = cloned.model_dump(mode="json")
    # The turn's monitor snapshot predates this dispatch, so record it for the gate.
    if ctx.deps.monitors is None:
        ctx.deps.monitors = MonitorContext()
    ctx.deps.monitors.armed.append(
        ArmedMonitor(
            id=str(body["monitor_id"]),
            kind="clone",
            subject_id=str(ctx.deps.project_id),
            name=WORKFLOW_CLONE_NAME,
            started_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return body


@effects.tool(
    toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
)
async def run_config(
    ctx: RunContext[TurnDeps],
    configfile: str,
    backend: str | None = None,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen workflow config through the app.

    Pick configfile from the clone's config files: glob config/ and the root
    config YAMLs when exec is available, else use a path the user names.
    backend is a name from the backends listed in the context. Left out, the
    run uses the default. targets are snakemake targets.
    extra_args are extra snakemake CLI args. Repeated --set-resources,
    --set-threads, --set-scatter, --set-resource-scopes and --config merge per
    key, the last value per key wins, and the backend's defaults apply
    underneath. --cores and --jobs tune the run within the backend's
    allocation. Destructive or state-faking flags (--unlock, --delete-*-output,
    --cleanup-*, --touch, --dry-run/-n, --directory) are refused.
    --profile, --workflow-profile, --executor, --configfile and --logger are
    set by the app and refused too; pass a config file through configfile.
    Returns a run reference immediately while the run executes in the
    background. Never poll it, the session resumes on its own once the run
    settles.
    """
    try:
        parse_client_args(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    try:
        created = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.start_session_run(
                db,
                access,
                calls.session_of(db, ctx.deps),
                configfile=configfile,
                targets=targets,
                snakemake_args=extra_args,
                pull=None,
                backend=backend,
            ),
            action="run",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    body = created.model_dump(mode="json")
    halt_turn(ctx.deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@effects.tool(toolset, touches=frozenset({"session"}))
async def monitor(
    ctx: RunContext[TurnDeps],
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm a watch over a run, or this project's workflow clone (pass the project id).

    Use it for a run id learned some other way, e.g. one the user names. A run or
    clone this session dispatched already carries its own monitor, never call this
    for one of those. timeout is in seconds, left out a clone gets its default
    deadline and a run none. Ends the turn, the session resumes once the watch fires.
    """
    try:
        subject = calls.uuid_arg(subject_id, "subject_id")
        armed = await calls.call(
            ctx.deps,
            lambda db, access: turn_actions.arm_session_monitor(
                db,
                access,
                calls.session_of(db, ctx.deps),
                subject_id=subject,
                timeout=timeout,
            ),
            action="monitor",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    body = armed.model_dump(mode="json")
    halt_turn(ctx.deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
    return body


@effects.tool(toolset, touches=frozenset())
async def get_run_status(
    ctx: RunContext[TurnDeps],
    run_id: str,
    log_lines: Annotated[int, Field(ge=0, le=200)] = 0,
    job: int | None = None,
) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id.

    A failed run lists every failed job's exception and traceback. A live run
    also lists its running and recent jobs. `board` lists the run's Inputs
    board as entry_id, title, origin. `log_lines` (0-200) adds the
    console tail. `job` (a snakemake job id) adds `job_log`, that job's last
    200 console lines, empty when it has none. A watched live run allows one
    read per turn.
    """
    return await get_run_status_impl(ctx.deps, run_id, log_lines=log_lines, job=job)


@effects.tool(toolset, touches=frozenset({"runs"}))
async def cancel_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Cancel a run you started in this session by its id.

    Refused for a run the user or another session started. A run that already
    finished answers `cancelled: false` with its status. A run a worker holds
    answers `cancelling: true` and settles CANCELLED within a monitor tick plus
    the pull.
    """
    try:
        cancelled = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.cancel_session_run_action(
                db,
                access,
                calls.session_of(db, ctx.deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="cancel_run",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return cancelled.model_dump(mode="json")
