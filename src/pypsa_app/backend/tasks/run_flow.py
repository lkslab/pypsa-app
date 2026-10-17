"""The one Prefect flow every run executes as, local or HPC alike.

One flow run is one app run: the flow-run id *is* ``Run.id``, so the flow
takes no parameters and loads its own row instead of being handed one. Local
and HPC runs alike execute through the same synchronous ``ComputeBackend``
seam (``services/runs/compute/``): ``prepare`` validates the workdir, ``launch``
creates the job, ``monitor`` polls its status and tails its console/events
streams onto ``run_jobs`` rows (``services/runs/record.py``) and the app-side
console log (``services/runs/storage.py``). Every status write goes through
the guarded ``transition`` (``services/runs/status.py``), so one writer wins
and its callback fires once. ``launch`` and ``monitor`` only observe: the flow
computes its ending once as an ``_Outcome`` and ``finalize``, the one
flow-side terminal writer, pulls the results back to the hub *before* it writes
the terminal status and fires the callback. That epilogue (stop the job if
needed, pull, terminal write, callback) runs inside the held concurrency
lease, for fresh and adopted runs alike, so a terminal status means the hub
workdir reflects the run and the run reads RUNNING while it is pulled, under a
heartbeat. A failed pull settles the run FAILED (or appends to a failing run's
reason). The reconciler and the cancel service are the only other terminal
writers.

A row settled by anyone else (a cancel, the reconciler) means the job must
stop, so the flow cancels it instead of writing over the row.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
import uuid  # noqa: TC003 Prefect resolves adopt_run_flow's parameter hint at runtime
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import TYPE_CHECKING

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.context import FlowRunContext, get_run_context
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import exclude_app_dir, project_dir
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services.networks.store import convert_due
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import (
    TRANSIENT_STATUSES,
    ComputeError,
    JobNotFoundError,
    compute_backend_for,
)
from pypsa_app.backend.services.runs.job_logs import enrich_failed_jobs
from pypsa_app.backend.services.runs.limits import (
    acquire_run_slots,
    ensure_run_limits_sync,
    hold_lease,
    release_lease,
    renew_lease,
)
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_PULL_SKIPPED,
    REASON_SUBMIT_FAILED,
    TERMINAL_STATUSES,
    apply_backend_status,
    bump_heartbeat,
    transition,
)
from pypsa_app.backend.settings import settings
from runner.events import parse_events
from runner.models import JobCreate

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from prefect.client.schemas import TaskRun
    from prefect.client.schemas.objects import State
    from prefect.tasks import Task

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner.control import Stream
    from runner.models import JobStatusResponse, Runtime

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

# How long `monitor` waits for `exited` after asking a settled row's job to stop.
_SETTLED_EXIT_TIMEOUT = 5.0

# The run row is inserted and committed by the API request that submitted this
# flow, which can still be in flight when a serve loop picks the flow up.
_LOAD_ATTEMPTS = 10
_LOAD_INTERVAL = 0.5
# 4xx refusals are written for the client, their detail becomes the reason.
_CLIENT_ERROR_STATUSES = range(400, 500)


class RunNotFoundError(RuntimeError):
    """There is no runnable row (or backend, or project) behind this flow run."""


class WorkflowFailedError(RuntimeError):
    """The run ended FAILED or CRASHED, so the flow run fails with it."""


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


class _BackendUnreachableError(RuntimeError):
    """Too many consecutive transient errors polling the compute backend."""


class _SettledElsewhereError(RuntimeError):
    """Another writer settled the row before or during launch."""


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
    # rsync filter patterns handed to `collect`, workdir-relative. None pulls
    # everything the backend allows. Only meaningful to a backend that pulls
    # outputs back to the hub, a no-op elsewhere.
    pull: list[str] | None
    # Workflow-declared cache patterns the backend's push must not delete.
    keep: list[str]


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
        pull=run.pull,
        keep=run.keep or [],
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
        backend = db.get(ComputeBackendRow, backend_id)
    if backend is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    return compute_backend_for(backend)


def _job_create(spec: RunSpec) -> JobCreate:
    return JobCreate(
        workdir_path=str(spec.workdir),
        configfile=spec.configfile,
        snakemake_args=spec.snakemake_args,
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
    backend), never for a permanent one (a bad workdir, a launch failure)."""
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

    Raises `_SettledElsewhereError` for a row already terminal when `create()`
    returns, so the flow's epilogue cancels the job just created. Observes
    only: a terminal is written by `finalize`, never here.
    """
    status = _with_heartbeat(
        spec.run_id,
        LAUNCH_HEARTBEAT_INTERVAL,
        backend.create,
        str(spec.run_id),
        _job_create(spec),
        spec.keep,
    )
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before launch could record it"
            raise RunNotFoundError(msg)
        if run.status in TERMINAL_STATUSES:
            raise _SettledElsewhereError
        apply_backend_status(db, run, status)
        db.commit()
    return status


# Seconds between heartbeat bumps while `create` or the pull runs, well inside
# the reconciler's stale window.
LAUNCH_HEARTBEAT_INTERVAL = 30.0
PULL_HEARTBEAT_INTERVAL = 30.0


def _with_heartbeat[T](
    run_id: uuid.UUID, interval: float, fn: Callable[..., T], *args: object
) -> T:
    """`fn(*args)` on this thread while a worker thread bumps the heartbeat.

    A slurm-ssh `create` mirrors the whole workdir to the cluster and `collect`
    pulls it back, so a large project keeps either busy for minutes, and the
    reconciler would read the silent row as a dead worker and crash the run.

    `fn` stays on the calling (flow) thread on purpose: a termination signal
    then interrupts `subprocess.run`, which kills the child transfer, so no
    rsync outlives the lease the flow is about to release.
    """
    stop = threading.Event()
    context = contextvars.copy_context()

    def beat() -> None:
        while not stop.wait(interval):
            bump_heartbeat(run_id)

    thread = threading.Thread(
        target=context.run, args=(beat,), name=f"heartbeat-{run_id}", daemon=True
    )
    thread.start()
    try:
        return fn(*args)
    finally:
        stop.set()
        thread.join(timeout=5)


def _drain(
    backend: ComputeBackend, spec: RunSpec, stream: Stream, offset: int
) -> tuple[str, int]:
    """Tail `stream` from `offset` until a chunk comes back short of the
    limit, so a backlog larger than one chunk still drains within one tick.

    "Short of the limit" is measured in the *bytes* a chunk consumed
    (`next_offset - offset`), never in `len(chunk.data)`: the backend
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


@dataclass(frozen=True)
class MonitorResult:
    """What `monitor` hands back: the job's final status and its event count."""

    status: JobStatusResponse
    events_seen: int  # parsed events across every tick of this monitor


@task(cache_policy=NO_CACHE)
def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
) -> MonitorResult:
    """Poll the job to completion, tailing its console and events streams.

    Observes only, never writes a terminal. A row found terminal on a tick was
    settled by someone else, so a job that has not exited is asked to stop
    once and given `_SETTLED_EXIT_TIMEOUT` to exit.

    The offsets are where each backend-side stream is read from: 0 for a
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
    events_seen = 0
    stop_deadline: float | None = None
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
            # (a backend restart, a slow response) is retried in place.
            if exc.status_code not in TRANSIENT_STATUSES:
                raise
            consecutive_errors += 1
            bump_heartbeat(spec.run_id)
            if consecutive_errors >= _MAX_CONSECUTIVE_MONITOR_ERRORS:
                raise _BackendUnreachableError from exc
            if stop_deadline is not None and time.monotonic() >= stop_deadline:
                return MonitorResult(status, events_seen)
            time.sleep(MONITOR_INTERVAL)
            continue

        consecutive_errors = 0
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            # Only `finalize` writes a flow-side terminal, after this returns,
            # so a terminal row here was settled elsewhere.
            settled_elsewhere = run.status in TERMINAL_STATUSES
            if events_text:
                events = parse_events(events_text)
                events_seen += len(events)
                failures = apply_events(db, run, events)
                enrich_failed_jobs(backend, str(spec.workdir), failures)
            run.heartbeat_at = utcnow()
            apply_backend_status(db, run, status)
            db.commit()

        if settled_elsewhere and status.state != "exited" and stop_deadline is None:
            _best_effort_cancel(spec, backend)
            stop_deadline = time.monotonic() + _SETTLED_EXIT_TIMEOUT
        if status.state == "exited":
            return MonitorResult(status, events_seen)
        if stop_deadline is not None and time.monotonic() >= stop_deadline:
            return MonitorResult(status, events_seen)
        time.sleep(MONITOR_INTERVAL)


def _row_settled(run_id: uuid.UUID) -> bool:
    """True when the row is terminal or gone.

    A failed read means not settled: the caller retries on its next check.
    """
    try:
        with new_session() as db:
            status = db.scalar(select(Run.status).where(Run.id == run_id))
    except Exception:
        logger.warning("Could not read the status of run %s", run_id, exc_info=True)
        return False
    return status is None or status in TERMINAL_STATUSES


def _acquire_or_take_over(spec: RunSpec, *, vm: bool, adoption: bool) -> uuid.UUID:
    """The lease id `_held_slots` should hold.

    A fresh run always acquires new slots, heartbeating on every wait so a
    run stuck behind its project's active run, or with no free VM slot,
    stays QUEUED and alive (`RUN_MAX_QUEUE_AGE` only punishes that once no
    worker is left, see `services/runs/reconcile.py`). A row settled meanwhile
    raises `_SettledElsewhereError`.
    Adoption instead tries the id already stored on the row, renewing it so
    the resumed monitor gets a full `LEASE_SECONDS` to work with; only when
    that id is missing or the stored lease is gone does it fall back to
    acquiring fresh, logged at WARNING since another run may have taken the
    project lock meanwhile — runner's own busy check then fails this run as
    it does today. That fallback also re-upserts the project's own limit
    first: a fresh run always creates it before ever reaching `_held_slots`,
    but the dead flow being adopted may have crashed before it got that far.
    """

    def _on_wait() -> None:
        bump_heartbeat(spec.run_id)
        if _row_settled(spec.run_id):
            raise _SettledElsewhereError

    if adoption:
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            stored = run.concurrency_lease_id if run is not None else None
        if stored is not None and renew_lease(stored):
            return stored
        logger.warning(
            "Run %s has no live stored lease to adopt, acquiring fresh slots",
            spec.run_id,
        )
        ensure_run_limits_sync(
            slots=settings.run_vm_slots if vm else None, project_id=spec.project_id
        )
    return acquire_run_slots(spec.project_id, vm=vm, on_wait=_on_wait)


def _write_lease_id(run_id: uuid.UUID, lease_id: uuid.UUID) -> None:
    """Persist the lease id on the row before it is used, in its own commit."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            msg = f"run {run_id} vanished before its lease could be recorded"
            raise RunNotFoundError(msg)
        run.concurrency_lease_id = lease_id
        db.commit()


def _clear_lease_id(run_id: uuid.UUID) -> None:
    """Best-effort clear of the row's stored lease id, called before release.

    A failure here must not fail the run: `release_lease` is what actually
    frees the slots, and a lingering id on an otherwise-settled row is
    harmless — the reconciler only ever reads it for a row it already
    considers adoptable.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                run.concurrency_lease_id = None
                db.commit()
    except Exception:
        logger.warning(
            "Failed to clear concurrency_lease_id for run %s", run_id, exc_info=True
        )


@contextmanager
def _held_slots(spec: RunSpec, *, adoption: bool, vm: bool) -> Iterator[None]:
    """Acquire (or take over) the run's slots, persisting the lease id on the
    row for as long as they are held, then release them.

    `vm` is the caller's own, already-resolved reading of the backend's
    runtime (`_supervise` computes it once from `_backend_runtime`) rather
    than a second health probe here: two probes can disagree on a transport
    blip, which would launch a VM without ever holding a `run-vm-slots` slot.

    The lease id is committed to the row right after it is acquired or taken
    over, before the caller does anything with the slots, so a flow that
    crashes anywhere after this point still leaves that id for the
    reconciler to renew or release by id alone. A failure to persist it
    releases the just-acquired lease instead of leaving it held for the full
    `LEASE_SECONDS`; caught as `BaseException` since Prefect's own
    cancellation would otherwise skip past it.

    On exit the row is cleared before the lease is released: the clear runs
    inside `hold_lease`'s own `with` block, ahead of its `finally`, so the
    slots are never freed while the row still claims a lease that is already
    gone. `entered` covers the one path that inner clear never runs for,
    `hold_lease`'s own `__enter__` failing before the block starts; its
    `finally` still releases the lease then, so the row is left clearing a
    lease that is already gone rather than one still held.
    """
    lease_id = _acquire_or_take_over(spec, vm=vm, adoption=adoption)
    try:
        _write_lease_id(spec.run_id, lease_id)
    except BaseException:
        release_lease(lease_id)
        raise
    entered = False
    try:
        with hold_lease(lease_id):
            entered = True
            try:
                yield
            finally:
                _clear_lease_id(spec.run_id)
    finally:
        if not entered:
            _clear_lease_id(spec.run_id)


def _best_effort_cancel(spec: RunSpec, backend: ComputeBackend) -> None:
    """Ask the backend to stop the job, swallowing (and logging) failure."""
    try:
        backend.cancel(str(spec.run_id), str(spec.workdir))
    except ComputeError:
        logger.warning(
            "Best-effort cancel failed for run %s", spec.run_id, exc_info=True
        )


class _Ending(Enum):
    """How a flow ending is carried out."""

    SETTLE = auto()
    # Adoption failed before its lease was held: a job the reconciler just
    # proved alive is neither stopped nor pulled, and the row is left alone
    # so its stale heartbeat brings the next reconcile pass back.
    SKIP_BARE_CRASH = auto()
    # A fresh run settled before launch created anything to stop or pull.
    SKIP_NOTHING_CREATED = auto()


class _Phase(Enum):
    """How far the flow got, which decides what an exception means."""

    PREPARE = auto()  # health probe, prepare
    ACQUIRE = auto()  # limits, slots, lease write, the pre-launch settled check
    LAUNCH = auto()  # from just before `launch`: a job may exist and be live
    MONITOR = auto()


@dataclass(frozen=True)
class _Outcome:
    """How the flow ends, computed once and carried out by `_epilogue`."""

    status: RunStatus  # target of the flow's one terminal transition
    exit_code: int | None = None
    reason: str | None = None
    stop_job: bool = False  # the job may still be live, so cancel it before the pull
    from_job: bool = False  # backend-reported, so `started_at` is backfilled
    ending: _Ending = _Ending.SETTLE
    reraise: bool = False  # the caught exception propagates once the row is settled
    # A push could have happened (a fresh run reached `launch`, or the job was
    # adopted), so the outputs are pulled back. Only then is a pull due.
    pull: bool = True
    # An adoption settled while it waited for fresh slots: the dead flow may
    # have pushed, but without its lease another run may own the mirror, so
    # the pull is skipped and `REASON_PULL_SKIPPED` lands on the row.
    pull_skipped: bool = False
    # Set only for a job-reported ending: True when monitor parsed no events.
    telemetry_missing: bool | None = None

    @classmethod
    def for_job(cls, result: MonitorResult) -> _Outcome:
        """The outcome for a job that has exited."""
        status = result.status
        missing = result.events_seen == 0
        if status.exit_code == 0:
            return cls(
                RunStatus.COMPLETED,
                exit_code=0,
                from_job=True,
                telemetry_missing=missing,
            )
        if status.exit_code is not None:
            reason = status.reason or REASON_NONZERO_EXIT.format(code=status.exit_code)
            return cls(
                RunStatus.FAILED,
                exit_code=status.exit_code,
                reason=reason,
                from_job=True,
                telemetry_missing=missing,
            )
        return cls(
            RunStatus.FAILED,
            reason=REASON_PROCESS_DIED,
            from_job=True,
            telemetry_missing=missing,
        )


def _outcome_for(exc: BaseException, *, phase: _Phase, adoption: bool) -> _Outcome:
    """The ending an exception at `phase` means, and whether it is re-raised.

    The flow settles on `_SettledElsewhereError`, `JobNotFoundError` and
    `_BackendUnreachableError` and re-raises everything else.
    """
    swallowed = isinstance(
        exc, (_SettledElsewhereError, JobNotFoundError, _BackendUnreachableError)
    )
    pushable = phase in (_Phase.LAUNCH, _Phase.MONITOR)
    return replace(
        _ending_for(exc, phase=phase, adoption=adoption),
        reraise=not swallowed,
        pull=pushable,
        pull_skipped=adoption and not pushable,
    )


def _ending_for(  # noqa: PLR0911 one flat mapping table, one return per ending
    exc: BaseException, *, phase: _Phase, adoption: bool
) -> _Outcome:
    """The status, reason and cleanup an exception at `phase` means.

    Cancellation arrives as a BaseException Prefect raises inside the flow, so
    anything that is not an `Exception` is CANCELLED, and the job is stopped
    only once one may exist (a fresh run from `LAUNCH` on, an adopted run once
    its lease is held).
    """
    adopted_live = adoption and phase is _Phase.MONITOR
    may_be_live = phase in (_Phase.LAUNCH, _Phase.MONITOR)
    if isinstance(exc, _SettledElsewhereError):
        if adoption or may_be_live:
            return _Outcome(RunStatus.CANCELLED, stop_job=True)
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_NOTHING_CREATED)
    if adoption and not adopted_live:
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_BARE_CRASH)
    if isinstance(exc, JobNotFoundError):
        return _Outcome(RunStatus.CRASHED, reason=REASON_JOB_UNKNOWN)
    if isinstance(exc, _BackendUnreachableError):
        return _Outcome(RunStatus.CRASHED, reason=REASON_BACKEND_UNREACHABLE)
    stop_job = may_be_live or adopted_live
    if not isinstance(exc, Exception):
        return _Outcome(RunStatus.CANCELLED, stop_job=stop_job)
    if isinstance(exc, PreparationError) or phase is _Phase.PREPARE:
        return _Outcome(RunStatus.FAILED, reason=REASON_PREPARATION_FAILED)
    if adoption:
        return _Outcome(
            RunStatus.FAILED, reason=REASON_ADOPTION_FAILED, stop_job=stop_job
        )
    if isinstance(exc, ComputeError) and exc.status_code in _CLIENT_ERROR_STATUSES:
        # 5xx details may carry paths, so only 4xx details become the reason.
        return _Outcome(RunStatus.FAILED, reason=exc.detail, stop_job=stop_job)
    return _Outcome(RunStatus.FAILED, reason=REASON_SUBMIT_FAILED, stop_job=stop_job)


def _convert_outputs(spec: RunSpec) -> None:
    """Convert the network files the run left in the hub workdir, before it settles.

    Under the heartbeat, since a large network keeps this busy for minutes.
    Whatever goes wrong is logged and the run settles regardless.
    """
    try:
        # Detached before converting: no connection is held for minutes.
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return
            project = run.project
            db.expunge_all()
        _with_heartbeat(
            spec.run_id,
            PULL_HEARTBEAT_INTERVAL,
            lambda: convert_due(project, run=run),
        )
    except Exception:
        logger.warning(
            "Converting networks for run %s failed",
            spec.run_id,
            extra={"run_id": str(spec.run_id)},
            exc_info=True,
        )


@task(cache_policy=NO_CACHE)
def finalize(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome
) -> RunStatus | None:
    """Pull the run's outputs back, then write the terminal and fire the callback.

    The one flow-side terminal writer. The write is a guarded `transition`, so
    a row already settled loses and only the winner's callback fires. Returns
    the row's settled status, None if it vanished.

    `backend.collect` runs first whenever `outcome.pull` is set, under a
    heartbeat, since a remote backend must pull whether or not the row already
    settled, and the run stays RUNNING until it returns. A `ComputeError` from
    it is a pull failure, folded into the outcome before the one `transition`:
    a COMPLETED run becomes FAILED, any other status keeps itself and appends
    the pull failure to its reason. Anything else propagates with no terminal write,
    leaving the row RUNNING for the reconciler.
    """
    pull_failure: str | None = None
    skipped_paths: list[str] | None = None
    if outcome.pull:
        try:
            collect_result = _with_heartbeat(
                spec.run_id,
                PULL_HEARTBEAT_INTERVAL,
                backend.collect,
                str(spec.run_id),
                str(spec.workdir),
                spec.pull,
            )
            skipped_paths = collect_result.skipped_paths
        except ComputeError as exc:
            logger.warning("Pull failed for run %s", spec.run_id, exc_info=True)
            pull_failure = f"pull failed: {exc.detail}"
            if outcome.status is RunStatus.COMPLETED:
                outcome = replace(outcome, status=RunStatus.FAILED, reason=pull_failure)
            else:
                reason = (
                    f"{outcome.reason}; {pull_failure}"
                    if outcome.reason
                    else pull_failure
                )
                outcome = replace(outcome, reason=reason)

    if outcome.pull:
        _convert_outputs(spec)

    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return None
        won = transition(
            db,
            spec.run_id,
            outcome.status,
            reason=outcome.reason,
            exit_code=outcome.exit_code,
            backfill_started=outcome.from_job,
        )
        if skipped_paths is not None:
            run.skipped_paths = skipped_paths
        if (
            outcome.telemetry_missing is not None
            and run.status is not RunStatus.CANCELLED
        ):
            run.telemetry_missing = outcome.telemetry_missing
        if outcome.pull_skipped:
            note = f"pull {REASON_PULL_SKIPPED}"
            run.status_reason = (
                f"{run.status_reason}; {note}" if run.status_reason else note
            )
        db.commit()
        settled = run.status
        pending = won.callback if won else None
    if pull_failure is not None and won is None:
        logger.warning(
            "Run %s was settled elsewhere; its %s", spec.run_id, pull_failure
        )
    send_pending(pending)
    return settled


def _epilogue(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome
) -> RunStatus | None:
    """Carry out an ending: stop the job if needed, pull, write the terminal.

    The stop runs before the pull, and both run inside the held lease when the
    flow entered one, since `ComputeBackend.cancel` blocks until the job is
    terminal and a second run must not wake to find it still live.
    """
    if outcome.ending is not _Ending.SETTLE:
        return None
    if outcome.stop_job:
        _best_effort_cancel(spec, backend)
    return finalize(spec, backend, outcome)


def _supervise(spec: RunSpec, backend: ComputeBackend, *, adoption: bool) -> None:
    """The whole flow body once the spec is loaded and the backend resolved:
    the union of what `run_workflow_flow` and `adopt_run_flow` each drove
    separately before, keyed on whether this is a fresh launch or a resumed
    monitor over a job the run's own dead flow already created.

    The ending is computed once, as an `_Outcome`, and `_epilogue` carries it
    out exactly once. When the flow entered its lease the epilogue runs inside
    it, so the lease is released only after the terminal write. The leased
    section never lets an exception escape before then, and what it caught is
    re-raised once `_held_slots` has exited. An ending before the lease runs
    the same epilogue unleased.

    Raises `WorkflowFailedError` when the row settles FAILED or CRASHED. An
    adoption failure before the lease is held propagates untouched, with no
    cancel and no terminal write, unless the row was settled elsewhere.
    """
    phase = _Phase.PREPARE
    settled: RunStatus | None = None
    exc: BaseException | None = None
    epilogue_ran = False
    outcome: _Outcome | None = None

    try:
        # Resolved once, up front, so `_held_slots` reuses this exact reading
        # instead of probing again.
        vm = _backend_runtime(backend) == "microvm"
        if not adoption:
            prepare(spec)
        phase = _Phase.ACQUIRE
        if not adoption:
            ensure_run_limits_sync(
                slots=settings.run_vm_slots if vm else None,
                project_id=spec.project_id,
            )
        with _held_slots(spec, adoption=adoption, vm=vm):
            try:
                if adoption:
                    phase = _Phase.MONITOR
                    result = monitor(
                        spec,
                        backend,
                        console_offset=storage.console_size(spec.run_id),
                        events_offset=0,
                    )
                else:
                    if _row_settled(spec.run_id):
                        raise _SettledElsewhereError  # noqa: TRY301 caught just below, mapped by `_outcome_for`
                    phase = _Phase.LAUNCH
                    launch(spec, backend)
                    phase = _Phase.MONITOR
                    result = monitor(spec, backend)
                outcome = _Outcome.for_job(result)
            except BaseException as caught:  # noqa: BLE001 the ending is computed and re-raised below, after the epilogue
                exc = caught
                outcome = _outcome_for(caught, phase=phase, adoption=adoption)
            epilogue_ran = True
            settled = _epilogue(spec, backend, outcome)
    except BaseException as caught:
        if epilogue_ran:
            raise
        exc = caught
        outcome = _outcome_for(caught, phase=phase, adoption=adoption)
        epilogue_ran = True
        settled = _epilogue(spec, backend, outcome)

    if exc is not None:
        if outcome.reraise:
            raise exc
        logger.warning(
            "run %s ending swallowed after settling",
            spec.run_id,
            exc_info=exc,
            extra={"run_id": str(spec.run_id)},
        )
    if settled is RunStatus.COMPLETED and exc is None:
        logger.info(
            "Run adoption flow completed" if adoption else "Run flow completed",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
    if settled in (RunStatus.FAILED, RunStatus.CRASHED):
        msg = f"run {spec.run_id} ended {settled.value}"
        raise WorkflowFailedError(msg)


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
        _supervise(spec, backend, adoption=False)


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
    resuming. Takes over the dead flow's own concurrency lease when the row
    still carries a live one (`_held_slots`), so an adopted run keeps the
    project lock and any VM slot its dead flow held instead of a second run
    slipping past runner's busy check while this one still runs.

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
        _supervise(spec, backend, adoption=True)


__all__ = [
    "ADOPT_FLOW_NAME",
    "MONITOR_INTERVAL",
    "RUN_FLOW_NAME",
    "TAIL_LIMIT",
    "MonitorResult",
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
