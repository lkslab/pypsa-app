"""The one Prefect flow every run executes as, local or HPC alike.

One flow run is one app run: the flow-run id *is* ``Run.id``, so the flow
takes no parameters and loads its own row instead of being handed one. Local
and HPC runs alike execute through the same synchronous ``ComputeBackend``
seam (``services/runs/compute/``): ``prepare`` validates the workdir, ``launch``
creates the job, ``monitor`` polls its status and tails its console/events
streams onto ``run_jobs`` rows (``services/runs/record.py``) and the app-side
console log (``services/runs/storage.py``). Both fire the run's callback
themselves on a fresh terminal transition, per ``apply_launcher_status``'s
own contract (``services/runs/status.py``); ``finalize`` is the catch-all for
every other way the flow ends — a forced crash, a preparation failure, a
submit-time exception, Prefect's own cancellation — and a guarded no-op
otherwise.
"""

from __future__ import annotations

import logging
import time
import uuid  # noqa: TC003 Prefect resolves adopt_run_flow's parameter hint at runtime
from dataclasses import dataclass
from typing import TYPE_CHECKING

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.context import FlowRunContext, get_run_context

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    utcnow,
)
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services.projects.workdir import (
    bundle_run_key,
    exclude_app_dir,
    project_dir,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.callback import (
    PendingCallback,
    pending_callback,
    send_pending,
)
from pypsa_app.backend.services.runs.compute import (
    TRANSIENT_STATUSES,
    ComputeError,
    JobNotFoundError,
    compute_backend_for,
)
from pypsa_app.backend.services.runs.limits import (
    ensure_run_limits_sync,
    hold_run_slots,
)
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
    TERMINAL_STATUSES,
    apply_launcher_status,
    bump_heartbeat,
)
from pypsa_app.backend.settings import settings
from snakedispatch.events import parse_events
from snakedispatch.models import JobCreate

if TYPE_CHECKING:
    from pathlib import Path

    from prefect.client.schemas import TaskRun
    from prefect.client.schemas.objects import State
    from prefect.tasks import Task

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from snakedispatch.control import Stream
    from snakedispatch.models import JobStatusResponse, Runtime

logger = logging.getLogger(__name__)

RUN_FLOW_NAME = "run-workflow"
ADOPT_FLOW_NAME = "adopt-run"

# How often `monitor` polls the compute backend and tails its streams.
MONITOR_INTERVAL = 2.0

# Bytes requested per tail call; a returned chunk this long is treated as
# possibly not the whole backlog, see `_drain`.
TAIL_LIMIT = 65536

# How many *consecutive* transient ComputeErrors `monitor` tolerates before
# giving up on the job as unreachable. At the default interval that is ~4
# minutes, long enough to ride out a backend restart, short enough not to
# poll a lost job forever.
_MAX_CONSECUTIVE_MONITOR_ERRORS = 120

# The run row is inserted and committed by the API request that submitted this
# flow, which can still be in flight when a serve loop picks the flow up.
_LOAD_ATTEMPTS = 10
_LOAD_INTERVAL = 0.5


class RunNotFoundError(RuntimeError):
    """There is no runnable row (or backend, or project) behind this flow run."""


class WorkflowFailedError(RuntimeError):
    """The run ended FAILED or CRASHED, so the flow run fails with it."""


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


class _BackendUnreachableError(RuntimeError):
    """Too many consecutive transient errors polling the compute backend."""


class _AlreadyTerminalError(RuntimeError):
    """The row was already terminal (a route cancel, the reconcile poller)
    by the time `launch` went to record its `create()` result.

    Raised only from `launch` itself, right after it has already cancelled
    the job it just created — never from a job that merely finished
    instantly, which is a fresh, real terminal transition `apply_launcher_status`
    records normally.
    """


@dataclass(frozen=True)
class RunSpec:
    """Everything the flow needs off the run row, read once and let go of.

    A run outlives any session it was loaded in: holding one open for the
    length of a workflow run would pin a pooled connection for hours.
    """

    run_id: uuid.UUID
    project_id: uuid.UUID
    backend_id: uuid.UUID
    # The checkout the run executes in, and whether it is the user's own
    # (registered) directory rather than an app-provisioned clone.
    workdir: Path
    in_place: bool
    workflow_url: str
    configfile: str | None
    snakemake_args: list[str] | None
    extra_files: dict[str, str] | None
    # Whether the run joins the between-workflow cache. A bundle submission
    # runs in pypsa-eur's `run.scenarios` form, which refuses `--cache`.
    cache: bool
    # rsync filter patterns handed to `collect`, workdir-relative. None pulls
    # everything the backend allows. Only meaningful to a backend that pulls
    # outputs back to the hub, a no-op elsewhere.
    pull: list[str] | None


def _flow_run_id() -> uuid.UUID:
    """This flow run's id, which is also the id of the run it executes."""
    context = get_run_context()
    flow_run = context.flow_run if isinstance(context, FlowRunContext) else None
    if flow_run is None:
        msg = "the run flow must execute inside a flow run"
        raise RuntimeError(msg)
    return flow_run.id


def _spec_from(run: Run) -> RunSpec:
    """Flatten a run and its project into the values the flow works from."""
    project = run.project
    if run.backend_id is None or run.project_id is None or project is None:
        msg = f"run {run.id} has no backend or project to execute in"
        raise RunNotFoundError(msg)
    in_place = project.path is not None
    return RunSpec(
        run_id=run.id,
        project_id=project.id,
        backend_id=run.backend_id,
        workdir=project_dir(project),
        in_place=in_place,
        workflow_url=run.workflow,
        configfile=run.configfile,
        snakemake_args=run.snakemake_args,
        extra_files=run.extra_files,
        cache=bundle_run_key(run.configfile or "") is None,
        pull=run.pull,
    )


def _load_spec(run_id: uuid.UUID) -> RunSpec:
    """Read the run row, waiting out the submitting request's commit."""
    for attempt in range(_LOAD_ATTEMPTS):
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                return _spec_from(run)
        if attempt < _LOAD_ATTEMPTS - 1:
            time.sleep(_LOAD_INTERVAL)
    msg = f"no run row for flow run {run_id}"
    raise RunNotFoundError(msg)


def _resolve_backend(backend_id: uuid.UUID) -> ComputeBackend:
    """The compute backend for a run's backend row, built straight from it.

    A task worker has no populated ``backend_registry`` (that is filled by the
    API's lifespan), so this loads the row itself and goes through
    ``compute_backend_for`` rather than the registry.
    """
    with new_session() as db:
        backend = db.get(SnakedispatchBackend, backend_id)
    if backend is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    return compute_backend_for(backend)


def _job_create(spec: RunSpec) -> JobCreate:
    return JobCreate(
        workdir_path=str(spec.workdir),
        configfile=spec.configfile,
        snakemake_args=spec.snakemake_args,
        extra_files=spec.extra_files,
        cache=spec.cache,
        max_duration_seconds=settings.run_max_duration,
    )


def _backend_runtime(backend: ComputeBackend) -> Runtime | None:
    """The backend's reported runtime, or `None` off an unreachable/no-op health."""
    health = backend.health()
    return health.runtime if health is not None else None


def _retryable_launch_error(
    _task: Task[..., object], _task_run: TaskRun, state: State[object]
) -> bool:
    """True only for a transient `ComputeError` (a backend restart, a slow
    launcher), never for a permanent one (a bad workdir, a launch failure)."""
    exc = state.data
    return isinstance(exc, ComputeError) and exc.status_code in TRANSIENT_STATUSES


@task(cache_policy=NO_CACHE)
def prepare(spec: RunSpec) -> None:
    """Validate the workflow clone is there, and leave it ready to execute.

    The workflow clone task is the only clone-maker, a run flow that finds no
    clone fails preparation rather than cloning one itself. A registered
    project's directory runs as-is: no clone, no checkout, nothing in the
    tree touched beyond the git-exclude line every checkout gets.
    """
    if not (spec.workdir / ".git").is_dir():
        if spec.in_place:
            msg = f"project directory is not a git repository: {spec.workdir}"
        else:
            msg = (
                f"project workdir {spec.workdir} has no workflow clone; clone one first"
            )
        raise PreparationError(msg)
    exclude_app_dir(spec.workdir)
    # A stale log from an earlier attempt at this same flow run must not be
    # appended to: monitor always tails console output from offset 0.
    storage.console_log_path(spec.run_id).unlink(missing_ok=True)


@task(
    retries=3,
    retry_delay_seconds=5,
    retry_condition_fn=_retryable_launch_error,
    cache_policy=NO_CACHE,
)
def launch(spec: RunSpec, backend: ComputeBackend) -> JobStatusResponse:
    """Create the job and apply its first status onto the row.

    A row already terminal *before* this call touched it (a route cancel,
    the reconcile poller) must never be resurrected into RUNNING with a job
    launched on top of whatever it already settled as: the job this call
    just created is cancelled instead, and `_AlreadyTerminalError` tells the
    caller to return without a callback. That check is on the row's status
    as found right after `create()`, before any write of this call's own —
    a job that simply finished instantly is a fresh, real terminal
    transition, not this case, and `apply_launcher_status` below records it
    normally, firing the callback itself exactly as its own docstring says
    ("so the caller fires a callback exactly once"): `finalize`'s own guard
    is what keeps that from ever colliding with a later forced terminal.
    """
    status = backend.create(str(spec.run_id), _job_create(spec))
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before launch could record it"
            raise RunNotFoundError(msg)
        already_terminal = run.status in TERMINAL_STATUSES
        if not already_terminal:
            fresh_terminal = apply_launcher_status(run, status)
            db.commit()
            if fresh_terminal:
                pending = pending_callback(run)
        else:
            db.commit()
    if not already_terminal:
        send_pending(pending)
        return status
    _best_effort_cancel(spec, backend)
    raise _AlreadyTerminalError


def _drain(
    backend: ComputeBackend, spec: RunSpec, stream: Stream, offset: int
) -> tuple[str, int]:
    """Tail `stream` from `offset` until a chunk comes back short of the
    limit, so a backlog larger than one chunk still drains within one tick.

    "Short of the limit" is measured in the *bytes* a chunk consumed
    (`next_offset - offset`), never in `len(chunk.data)`: the launcher
    decodes up to `TAIL_LIMIT` bytes with `errors="replace"`, so a chunk
    built from multi-byte UTF-8 can consume the full byte limit while
    decoding to fewer characters, and comparing characters against a byte
    limit would stop the drain early and lose the remainder.
    """
    parts: list[str] = []
    while True:
        chunk = backend.tail(
            str(spec.run_id), str(spec.workdir), stream, offset, TAIL_LIMIT
        )
        if chunk.data:
            parts.append(chunk.data)
        consumed = chunk.next_offset - offset
        offset = chunk.next_offset
        if consumed < TAIL_LIMIT:
            return "".join(parts), offset


@task(cache_policy=NO_CACHE)
def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
) -> JobStatusResponse:
    """Poll the job to completion, tailing its console and events streams.

    The offsets are where each launcher-side stream is read from: 0 for a
    fresh launch, and for an adopted run the app-side log's size (console)
    plus 0 (events), so the console copy resumes where the file ends and the
    event log replays in full onto ``apply_events``' idempotent upserts.

    A `JobNotFoundError` means the job is genuinely gone (never cancelled by
    this flow), so it propagates to the caller as-is. A transient
    `ComputeError` — from the status call or from either tail, the whole
    tick shares one retry budget — bumps the heartbeat and is retried in
    place, including a tick where the job has already exited: abandoning
    that one instead would drop the final drain and misreport an otherwise
    healthy completion as a failure. Past `_MAX_CONSECUTIVE_MONITOR_ERRORS`
    in a row, the backend is presumed lost for good and this raises
    `_BackendUnreachableError` instead of polling forever. Any other
    `ComputeError` propagates.

    The console drain is persisted immediately after it succeeds, before
    the events drain runs: if the events drain is what hits a transient
    error, the console text already landed and its offset already advanced
    for real, so retrying the tick (which re-reads console from that new
    offset) never re-fetches or loses it.
    """
    consecutive_errors = 0
    while True:
        try:
            status = backend.status(str(spec.run_id), str(spec.workdir))
            console_text, console_offset = _drain(
                backend, spec, "console", console_offset
            )
            if console_text:
                storage.append_console(spec.run_id, console_text)
            events_text, events_offset = _drain(backend, spec, "events", events_offset)
        except ComputeError as exc:
            # A JobNotFoundError (never transient, always 404) and any other
            # permanent ComputeError propagate as-is; only a transient one
            # (a backend restart, a slow launcher) is retried in place.
            if exc.status_code not in TRANSIENT_STATUSES:
                raise
            consecutive_errors += 1
            bump_heartbeat(spec.run_id)
            if consecutive_errors >= _MAX_CONSECUTIVE_MONITOR_ERRORS:
                raise _BackendUnreachableError from exc
            time.sleep(MONITOR_INTERVAL)
            continue

        consecutive_errors = 0
        pending: PendingCallback | None = None
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            if events_text:
                apply_events(db, run, parse_events(events_text))
            run.heartbeat_at = utcnow()
            # apply_launcher_status's own docstring: "the caller fires a
            # callback exactly once" on a fresh transition — finalize's own
            # guard is what keeps a later forced terminal from colliding
            # with whatever this tick already settled and notified.
            fresh_terminal = apply_launcher_status(run, status)
            db.commit()
            if fresh_terminal:
                pending = pending_callback(run)
        send_pending(pending)

        if status.state == "exited":
            return status
        time.sleep(MONITOR_INTERVAL)


def _launch_and_monitor(spec: RunSpec, backend: ComputeBackend) -> JobStatusResponse:
    """Run `launch`+`monitor` holding the project's run lock, plus a run VM
    slot when the backend reports `microvm`.

    No timeout on the wait. A run behind its project's active run, or with no
    free VM slot, stays QUEUED, which `RUN_MAX_QUEUE_AGE` only punishes once
    no worker is alive to eventually pick it up (`services/runs/reconcile.py`).
    """
    vm = _backend_runtime(backend) == "microvm"
    ensure_run_limits_sync(
        slots=settings.run_vm_slots if vm else None, project_id=spec.project_id
    )
    with hold_run_slots(spec.project_id, vm=vm):
        launch(spec, backend)
        return monitor(spec, backend)


def _best_effort_cancel(spec: RunSpec, backend: ComputeBackend) -> None:
    """Ask the backend to stop the job, swallowing (and logging) failure."""
    try:
        backend.cancel(str(spec.run_id), str(spec.workdir))
    except ComputeError:
        logger.warning(
            "Best-effort cancel failed for run %s", spec.run_id, exc_info=True
        )


def _coarse_outcome(
    status: JobStatusResponse,
) -> tuple[RunStatus, int | None, str | None]:
    """The row's terminal status/exit_code/reason for a job that has exited."""
    if status.exit_code == 0:
        return RunStatus.COMPLETED, status.exit_code, None
    if status.exit_code is not None:
        reason = REASON_NONZERO_EXIT.format(code=status.exit_code)
        return RunStatus.FAILED, status.exit_code, reason
    return RunStatus.FAILED, None, REASON_PROCESS_DIED


@task(cache_policy=NO_CACHE)
def finalize(
    spec: RunSpec,
    backend: ComputeBackend,
    status: RunStatus,
    exit_code: int | None,
    reason: str | None,
) -> None:
    """Force the terminal snapshot, pull the run's outputs back, and pin the
    project's ground truth.

    The catch-all terminal-and-callback site for every path that does not
    reach one on its own: `launch`/`monitor` already fire the callback
    themselves on the fresh transition `apply_launcher_status` reports for a
    job that ran to completion, so by the time this runs for that path the
    row is already terminal and the status/exit_code/reason write below is a
    guarded no-op. For every other path (a forced CRASHED, a preparation
    failure, a submit-time exception, Prefect's own cancellation), nothing
    has written the row yet, and this is what does, guarded on it not
    already being terminal, which is the same guard that keeps a
    route-cancelled or reconcile-forced row from being clobbered back to
    whatever this flow computed on its own, and the callback from ever
    firing twice for one row.

    `backend.collect` runs on every path regardless, before the row is even
    loaded. A backend whose runs already execute at the hub answers with an
    empty result and no call, so this costs nothing there, and a backend
    that pulls remote outputs back must do so whether the row already
    settled or not. Its `skipped_paths` and a pull failure's reason are
    written unconditionally (the `fresh_terminal` guard above covers status
    only), a failure's detail appended to any existing reason with `"; "`
    rather than replacing it.
    """
    try:
        collect_result = backend.collect(str(spec.run_id), str(spec.workdir), spec.pull)
        pull_failure: str | None = None
    except ComputeError as exc:
        logger.warning("Pull failed for run %s", spec.run_id, exc_info=True)
        collect_result = None
        pull_failure = exc.detail

    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return
        fresh_terminal = run.status not in TERMINAL_STATUSES
        if fresh_terminal:
            run.status = status
            run.exit_code = exit_code
            run.status_reason = reason
            run.completed_at = utcnow()
        if collect_result is not None:
            run.skipped_paths = collect_result.skipped_paths
        if pull_failure is not None:
            pull_reason = f"pull failed: {pull_failure}"
            run.status_reason = (
                f"{run.status_reason}; {pull_reason}"
                if run.status_reason
                else pull_reason
            )
        # A registered project's HEAD tracks the user's own commits, so the
        # registration pin never moves with a run.
        project = db.get(Project, spec.project_id)
        if (
            project is not None
            and project.path is None
            and project.workflow_sha is None
            and run.git_sha
        ):
            project.workflow_sha = run.git_sha
        db.commit()
        if fresh_terminal:
            pending = pending_callback(run)
    if pending:
        send_pending(pending)


@flow(name=RUN_FLOW_NAME)
def run_workflow_flow() -> None:
    """Execute the run whose id is this flow run's id.

    Raises when the run ends FAILED or CRASHED, so the flow run's state and
    the row's status tell the same story.
    """
    run_id = _flow_run_id()
    with bound(run_id=run_id):
        # A fresh subprocess per flow run never ran configure_logging, so
        # nothing app-side would otherwise be correlated or formatted.
        configure_logging(settings.resolved_log_format)
        spec = _load_spec(run_id)
        logger.info(
            "Run flow started",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
        # First write after the row loads, so a row that sat QUEUED past
        # pickup, or a slow workdir/backend resolution, never reads as
        # heartbeat-less to the reconcile poller before prepare/launch do.
        bump_heartbeat(spec.run_id)
        backend = _resolve_backend(spec.backend_id)

        # Cancellation arrives as a BaseException Prefect raises inside the
        # flow; it never reaches an `except Exception`, so CANCELLED is the
        # default and the paths that know better overwrite it. It is also
        # what "the row was already terminal before launch" leaves behind,
        # since finalize's own guard is what actually protects that row.
        status = RunStatus.CANCELLED
        exit_code: int | None = None
        reason: str | None = None
        # Whether an exception happened at or after the launch call, versus
        # still within preparation, is what tells REASON_SUBMIT_FAILED from
        # REASON_PREPARATION_FAILED apart in the catch-all below.
        reached_launch = False
        # True from the moment launch is about to be called until monitor
        # confirms the job exited (or a 404 confirms it is already gone): the
        # window in which the finally below must still try to stop it for an
        # unexpected error or a threshold give-up. Set before the call, not
        # after it returns — launch's own backend.create() can succeed and
        # then a later step inside launch (a DB write) still raise, and that
        # already-live job must not be left orphaned just because launch
        # itself never returned. A stray cancel against a job that in fact
        # never got created is harmless: _best_effort_cancel swallows a 404
        # as a warning.
        may_still_be_running = False
        # True once launch's own already-terminal branch has cancelled the
        # job it just created, so the finally below never asks for a second,
        # redundant cancel on top of it.
        already_cancelled_by_launch = False

        try:
            prepare(spec)
            reached_launch = True
            may_still_be_running = True
            job_status = _launch_and_monitor(spec, backend)
            may_still_be_running = False
            status, exit_code, reason = _coarse_outcome(job_status)
            if status is RunStatus.COMPLETED:
                logger.info(
                    "Run flow completed",
                    extra={
                        "workflow": spec.workflow_url,
                        "configfile": spec.configfile,
                    },
                )
        except _AlreadyTerminalError:
            # launch already cancelled the job it just created; the row is
            # left exactly as it already settled, with no callback from here.
            already_cancelled_by_launch = True
            return
        except PreparationError:
            status, reason = RunStatus.FAILED, REASON_PREPARATION_FAILED
            raise
        except JobNotFoundError:
            # Confirmed gone (a 404), never cancelled by this flow: nothing
            # left to try stopping.
            may_still_be_running = False
            status, reason = RunStatus.CRASHED, REASON_JOB_UNKNOWN
        except _BackendUnreachableError:
            # Given up on as unreachable, not confirmed gone: a job merely
            # unreachable behind a flaky backend should not also be asked to
            # cancel itself on top of being given up on locally.
            may_still_be_running = False
            status, reason = RunStatus.CRASHED, REASON_BACKEND_UNREACHABLE
        except Exception:
            status = RunStatus.FAILED
            reason = (
                REASON_SUBMIT_FAILED if reached_launch else REASON_PREPARATION_FAILED
            )
            raise
        finally:
            if not already_cancelled_by_launch and (
                may_still_be_running or status is RunStatus.CANCELLED
            ):
                _best_effort_cancel(spec, backend)
            finalize(spec, backend, status, exit_code, reason)

        if status in (RunStatus.FAILED, RunStatus.CRASHED):
            msg = f"run {spec.run_id} ended {status.value}"
            raise WorkflowFailedError(msg)


@flow(name=ADOPT_FLOW_NAME)
def adopt_run_flow(run_id: uuid.UUID) -> None:
    """Resume monitoring a run whose own flow died but whose job may live.

    ``run_workflow_flow`` minus prepare and launch: the job was already
    created by the flow that died, so this only monitors it to completion,
    resuming the console copy from the app-side log's size and replaying the
    event log in full onto ``apply_events``' idempotent upserts. Parameterized
    (unlike the primary flow, whose flow-run id *is* the run id) because the
    run's own flow-run id is taken — Prefect will not mint it twice.

    Never calls ``prepare``: it truncates the console log this flow is
    resuming.

    Raises when the run ends FAILED or CRASHED, so the flow run's state and
    the row's status tell the same story.
    """
    with bound(run_id=run_id):
        configure_logging(settings.resolved_log_format)
        spec = _load_spec(run_id)
        logger.info(
            "Run adoption flow started",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
        # First write after the row loads, so the reconcile poller's stale
        # rule stays quiet while the backend resolves.
        bump_heartbeat(spec.run_id)
        backend = _resolve_backend(spec.backend_id)

        # CANCELLED is what Prefect's own cancellation (a BaseException)
        # leaves behind, and the paths that know better overwrite it.
        status = RunStatus.CANCELLED
        exit_code: int | None = None
        reason: str | None = None
        may_still_be_running = True

        try:
            job_status = monitor(
                spec,
                backend,
                console_offset=storage.console_size(spec.run_id),
                events_offset=0,
            )
            may_still_be_running = False
            status, exit_code, reason = _coarse_outcome(job_status)
            if status is RunStatus.COMPLETED:
                logger.info(
                    "Run adoption flow completed",
                    extra={
                        "workflow": spec.workflow_url,
                        "configfile": spec.configfile,
                    },
                )
        except JobNotFoundError:
            # Confirmed gone (a 404): nothing left to try stopping.
            may_still_be_running = False
            status, reason = RunStatus.CRASHED, REASON_JOB_UNKNOWN
        except _BackendUnreachableError:
            # Given up on as unreachable, not confirmed gone: no cancel on
            # top of giving up.
            may_still_be_running = False
            status, reason = RunStatus.CRASHED, REASON_BACKEND_UNREACHABLE
        except Exception:
            status, reason = RunStatus.FAILED, REASON_ADOPTION_FAILED
            raise
        finally:
            if may_still_be_running or status is RunStatus.CANCELLED:
                _best_effort_cancel(spec, backend)
            finalize(spec, backend, status, exit_code, reason)

        if status in (RunStatus.FAILED, RunStatus.CRASHED):
            msg = f"run {spec.run_id} ended {status.value}"
            raise WorkflowFailedError(msg)


__all__ = [
    "ADOPT_FLOW_NAME",
    "MONITOR_INTERVAL",
    "RUN_FLOW_NAME",
    "TAIL_LIMIT",
    "PreparationError",
    "RunNotFoundError",
    "RunSpec",
    "WorkflowFailedError",
    "adopt_run_flow",
    "finalize",
    "launch",
    "monitor",
    "prepare",
    "run_workflow_flow",
]
