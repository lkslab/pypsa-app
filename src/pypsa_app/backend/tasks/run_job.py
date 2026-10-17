"""The body of a claimed ``run`` job, local or HPC alike.

``execute_run`` is the plain function the worker child calls: it loads the run
row by id, resolves its ``ComputeBackend`` and drives the run through the
synchronous seam (``services/runs/compute/``). ``prepare`` validates the
workdir, ``launch`` creates the job, ``monitor`` polls its status and tails its
console/events streams onto ``run_jobs`` rows (``services/runs/record.py``) and
the app-side console log (``services/runs/storage.py``). Every status write
goes through the guarded ``transition`` (``services/runs/status.py``), so one
writer wins, its callback fires once and a terminal write closes the run's
``jobs`` row. ``launch`` and ``monitor`` only observe: the ending is computed
once as an ``_Outcome`` and ``finalize``, the one terminal writer here, pulls
the results back to the hub *before* it writes the terminal status and fires
the callback, so a terminal status means the hub workdir reflects the run and
the run reads RUNNING while it is pulled. A failed pull settles the run FAILED
(or appends to a failing run's reason). The reconcile sweep and the cancel
service are the only other terminal writers.

A cancel request is the ``cancel_requested`` flag on the run's open job row,
read on every monitor tick and during the busy poll. A row settled by anyone
else means the job must stop, so the run cancels it instead of writing over
the row. A claim lost mid-run (``WorkerStopping``) leaves the job live and the
row untouched for the adopting worker, which resumes at ``monitor`` from the
app-side console offset.
"""

from __future__ import annotations

import logging
import time
import uuid  # noqa: TC003 RunSpec is a dataclass, its hints resolve at runtime
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import exclude_app_dir, project_dir
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus
from pypsa_app.backend.services.networks.store import convert_due
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import (
    TRANSIENT_STATUSES,
    ComputeBusyError,
    ComputeError,
    JobNotFoundError,
    compute_backend_for,
)
from pypsa_app.backend.services.runs.job_logs import enrich_failed_jobs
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
    apply_backend_status,
    transition,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.scope import job_scope
from runner.events import parse_events
from runner.models import JobCreate

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner.control import Stream
    from runner.models import JobStatusResponse

logger = logging.getLogger(__name__)

# Transient `ComputeError` retries `launch` makes after the first attempt, and
# the pause between them.
LAUNCH_ATTEMPTS = 3
LAUNCH_RETRY_SECONDS = 5.0

# Pause between `create` attempts while the exec host has no free slot.
BUSY_POLL_SECONDS = 10.0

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

# 4xx refusals are written for the client, their detail becomes the reason.
_CLIENT_ERROR_STATUSES = range(400, 500)


class RunNotFoundError(RuntimeError):
    """There is no runnable row (or backend, or project) behind this job."""


class WorkflowFailedError(RuntimeError):
    """The run ended FAILED or CRASHED, so the job body fails with it."""


class WorkerStopping(BaseException):
    """The worker is shutting down; raised by the child's SIGTERM handler.

    The run is left as it is, job live, so the adopting worker resumes it. Not
    raised inside ``stop_deferred``.
    """


class _StopGate:
    """Whether a stop may raise now, and whether one arrived while it may not."""

    deferred = False
    pending = False


_gate = _StopGate()


@contextmanager
def stop_deferred() -> Iterator[None]:
    """Hold off ``WorkerStopping`` across a write that must reach its callback.

    A stop arriving inside is recorded on the gate and the body finishes; the
    process then exits on its own.
    """
    _gate.deferred = True
    _gate.pending = False
    try:
        yield
    finally:
        _gate.deferred = False


def deliver_stop() -> None:
    """The child's SIGTERM handler body: raise ``WorkerStopping`` unless deferred."""
    if _gate.deferred:
        _gate.pending = True
        return
    raise WorkerStopping


def stop_arrived_while_deferred() -> bool:
    return _gate.pending


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


class _BackendUnreachableError(RuntimeError):
    """Too many consecutive transient errors polling the compute backend."""


class _SettledElsewhereError(RuntimeError):
    """Another writer settled the row before or during launch."""


@dataclass(frozen=True)
class RunSpec:
    """Everything the run needs off the run row, read once and let go of.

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


def _spec_from(run: Run) -> RunSpec:
    """Flatten a run and its project into the values the run works from."""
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
    """Read the run row once: it is committed before its job is claimable.

    A job whose row is gone has nothing to run, so it is closed.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is not None:
            return _spec_from(run)
        jobs.mark_done(db, "run", run_id)
        db.commit()
    msg = f"no run row for job {run_id}"
    raise RunNotFoundError(msg)


def _resolve_backend(backend_id: uuid.UUID) -> ComputeBackend:
    """The compute backend for a run's backend row, built straight from it.

    A worker child has no populated ``backend_registry`` (that is filled by the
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


def prepare(spec: RunSpec) -> None:
    """Validate the workflow clone is there, and leave it ready to execute.

    The workflow clone task is the only clone-maker, a run that finds no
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
    # A stale log from an earlier attempt at this same run must not be
    # appended to: monitor always tails console output from offset 0.
    storage.console_log_path(spec.run_id).unlink(missing_ok=True)


def launch(spec: RunSpec, backend: ComputeBackend) -> JobStatusResponse:
    """Create the job and apply its first status onto the row.

    Raises `_SettledElsewhereError` for a row already terminal when `create()`
    returns, so the epilogue cancels the job just created. Observes only: a
    terminal is written by `finalize`, never here.

    A `ComputeBusyError` from `create` means the exec host has no free slot:
    the run stays QUEUED and polls until it is admitted or the row settles or
    a cancel is requested. Any other transient `ComputeError` is retried in
    place up to `LAUNCH_ATTEMPTS` times, `LAUNCH_RETRY_SECONDS` apart; a
    permanent one propagates.
    """
    retries = 0
    while True:
        try:
            status = backend.create(str(spec.run_id), _job_create(spec), spec.keep)
        except ComputeBusyError as exc:
            if _stop_requested(spec.run_id):
                raise _SettledElsewhereError from exc
            time.sleep(BUSY_POLL_SECONDS)
        except ComputeError as exc:
            if exc.status_code not in TRANSIENT_STATUSES or retries >= LAUNCH_ATTEMPTS:
                raise
            retries += 1
            logger.warning(
                "Launch of run %s failed transiently, retry %d/%d",
                spec.run_id,
                retries,
                LAUNCH_ATTEMPTS,
                exc_info=True,
            )
            time.sleep(LAUNCH_RETRY_SECONDS)
        else:
            break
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
    cancel_requested: bool = False  # the job row carried the cancel flag


def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
) -> MonitorResult:
    """Poll the job to completion, tailing its console and events streams.

    Observes only, never writes a terminal. A row found terminal on a tick was
    settled by someone else, and a job row carrying `cancel_requested` is a
    cancel request: either way a job that has not exited is asked to stop once
    and given `_SETTLED_EXIT_TIMEOUT` to exit, and a cancel request is carried
    on the result.

    The offsets are where each backend-side stream is read from: 0 for a
    fresh launch, and for an adopted run the app-side log's size (console)
    plus 0 (events), so the console copy resumes where the file ends and the
    event log replays in full onto ``apply_events``' idempotent upserts.

    A `JobNotFoundError` means the job is genuinely gone (never cancelled by
    this run), so it propagates to the caller as-is. A transient
    `ComputeError` — from the status call or from either tail, the whole
    tick shares one retry budget, is retried in place, including a tick where
    the job has already exited: abandoning that one instead would drop the
    final drain and misreport an otherwise healthy completion as a failure.
    Past `_MAX_CONSECUTIVE_MONITOR_ERRORS` in a row, the backend is presumed
    lost for good and this raises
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
    cancel_requested = False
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
            if consecutive_errors >= _MAX_CONSECUTIVE_MONITOR_ERRORS:
                raise _BackendUnreachableError from exc
            if stop_deadline is not None and time.monotonic() >= stop_deadline:
                return MonitorResult(status, events_seen, cancel_requested)
            time.sleep(MONITOR_INTERVAL)
            continue

        consecutive_errors = 0
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            # Only `finalize` writes a terminal here, after this returns, so a
            # terminal row here was settled elsewhere.
            settled_elsewhere = run.status in TERMINAL_STATUSES
            job = jobs.open_job(db, "run", spec.run_id)
            cancel_requested = cancel_requested or (
                job is not None and job.cancel_requested
            )
            if events_text:
                events = parse_events(events_text)
                events_seen += len(events)
                failures = apply_events(db, run, events)
                enrich_failed_jobs(backend, str(spec.workdir), failures)
            apply_backend_status(db, run, status)
            db.commit()

        if (
            (settled_elsewhere or cancel_requested)
            and status.state != "exited"
            and stop_deadline is None
        ):
            _best_effort_cancel(spec, backend)
            stop_deadline = time.monotonic() + _SETTLED_EXIT_TIMEOUT
        if status.state == "exited":
            return MonitorResult(status, events_seen, cancel_requested)
        if stop_deadline is not None and time.monotonic() >= stop_deadline:
            return MonitorResult(status, events_seen, cancel_requested)
        time.sleep(MONITOR_INTERVAL)


def _stop_requested(run_id: uuid.UUID) -> bool:
    """True when the row is terminal or gone, or its job carries a cancel request.

    A failed read means not requested: the caller retries on its next check.
    """
    try:
        with new_session() as db:
            status = db.scalar(select(Run.status).where(Run.id == run_id))
            job = jobs.open_job(db, "run", run_id)
    except Exception:
        logger.warning("Could not read the state of run %s", run_id, exc_info=True)
        return False
    return (
        status is None
        or status in TERMINAL_STATUSES
        or (job is not None and job.cancel_requested)
    )


def _row_settled(run_id: uuid.UUID) -> bool:
    """True when the row is terminal or gone. A failed read means not settled."""
    try:
        with new_session() as db:
            status = db.scalar(select(Run.status).where(Run.id == run_id))
    except Exception:
        logger.warning("Could not read the status of run %s", run_id, exc_info=True)
        return False
    return status is None or status in TERMINAL_STATUSES


def _best_effort_cancel(spec: RunSpec, backend: ComputeBackend) -> None:
    """Ask the backend to stop the job, swallowing (and logging) failure."""
    try:
        backend.cancel(str(spec.run_id), str(spec.workdir))
    except ComputeError:
        logger.warning(
            "Best-effort cancel failed for run %s", spec.run_id, exc_info=True
        )


class _Ending(Enum):
    """How an ending is carried out."""

    SETTLE = auto()
    # The worker is stopping: no cancel, no pull, no terminal write, so the job
    # stays live for the worker that adopts it.
    SKIP_RELEASED = auto()
    # A fresh run settled before launch created anything to stop or pull.
    SKIP_NOTHING_CREATED = auto()


class _Phase(Enum):
    """How far the run got, which decides what an exception means."""

    PREPARE = auto()  # prepare, the pre-launch settled check
    LAUNCH = auto()  # from just before `launch`: a job may exist and be live
    MONITOR = auto()


@dataclass(frozen=True)
class _Outcome:
    """How the run ends, computed once and carried out by `_epilogue`."""

    status: RunStatus  # target of the run's one terminal transition
    exit_code: int | None = None
    reason: str | None = None
    stop_job: bool = False  # the job may still be live, so cancel it before the pull
    from_job: bool = False  # backend-reported, so `started_at` is backfilled
    ending: _Ending = _Ending.SETTLE
    reraise: bool = False  # the caught exception propagates once the row is settled
    # A push could have happened (a fresh run reached `launch`, or the job was
    # adopted), so the outputs are pulled back. Only then is a pull due.
    pull: bool = True
    # Set only for a job-reported ending: True when monitor parsed no events.
    telemetry_missing: bool | None = None

    @classmethod
    def for_job(cls, result: MonitorResult) -> _Outcome:
        """The outcome for a job that has exited."""
        if result.cancel_requested:
            return cls(RunStatus.CANCELLED)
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

    The run settles on `_SettledElsewhereError`, `JobNotFoundError` and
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
    )


def _ending_for(  # noqa: PLR0911 one flat mapping table, one return per ending
    exc: BaseException, *, phase: _Phase, adoption: bool
) -> _Outcome:
    """The status, reason and cleanup an exception at `phase` means.

    `WorkerStopping` leaves everything as it is. Any other non-`Exception` is
    CANCELLED, and the job is stopped only once one may exist (a fresh run
    from `LAUNCH` on, an adopted run always).
    """
    if isinstance(exc, WorkerStopping):
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_RELEASED)
    may_be_live = phase in (_Phase.LAUNCH, _Phase.MONITOR)
    if isinstance(exc, _SettledElsewhereError):
        if may_be_live:
            return _Outcome(RunStatus.CANCELLED, stop_job=True)
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_NOTHING_CREATED)
    if isinstance(exc, JobNotFoundError):
        return _Outcome(RunStatus.CRASHED, reason=REASON_JOB_UNKNOWN)
    if isinstance(exc, _BackendUnreachableError):
        return _Outcome(RunStatus.CRASHED, reason=REASON_BACKEND_UNREACHABLE)
    stop_job = may_be_live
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
        convert_due(project, run=run)
    except Exception:
        logger.warning(
            "Converting networks for run %s failed",
            spec.run_id,
            exc_info=True,
        )


def finalize(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome
) -> RunStatus | None:
    """Pull the run's outputs back, then write the terminal and fire the callback.

    The one terminal writer of the run body. The write is a guarded `transition`, so
    a row already settled loses and only the winner's callback fires. Returns
    the row's settled status, None if it vanished.

    `backend.collect` runs first whenever `outcome.pull` is set, since a remote
    backend must pull whether or not the row already settled, and the run stays
    RUNNING until it returns. A `ComputeError` from
    it is a pull failure, folded into the outcome before the one `transition`:
    a COMPLETED run becomes FAILED, any other status keeps itself and appends
    the pull failure to its reason. Anything else propagates with no terminal write,
    leaving the row RUNNING for the adopting worker.
    """
    pull_failure: str | None = None
    skipped_paths: list[str] | None = None
    if outcome.pull:
        try:
            collect_result = backend.collect(
                str(spec.run_id), str(spec.workdir), spec.pull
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

    with stop_deferred():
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

    The stop runs before the pull, since `ComputeBackend.cancel` blocks until
    the job is terminal and the pull must see its final files.
    """
    if outcome.ending is not _Ending.SETTLE:
        return None
    if outcome.stop_job:
        _best_effort_cancel(spec, backend)
    return finalize(spec, backend, outcome)


def _supervise(
    spec: RunSpec, backend: ComputeBackend, *, adoption: bool
) -> RunStatus | None:
    """The run body once the spec is loaded and the backend resolved: a fresh
    launch, or a resumed monitor over a job a dead worker already created.

    The ending is computed once, as an `_Outcome`, and `_epilogue` carries it
    out exactly once; what was caught is re-raised afterwards. `WorkerStopping`
    skips the epilogue entirely.

    Returns the row's settled status, None when the epilogue wrote nothing.
    Raises `WorkflowFailedError` when the row settles FAILED or CRASHED.
    """
    phase = _Phase.MONITOR if adoption else _Phase.PREPARE
    exc: BaseException | None = None
    try:
        if adoption:
            result = monitor(
                spec,
                backend,
                console_offset=storage.console_size(spec.run_id),
                events_offset=0,
            )
        else:
            prepare(spec)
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
    settled = _epilogue(spec, backend, outcome)

    if exc is not None:
        if outcome.reraise:
            raise exc
        logger.warning(
            "run %s ending swallowed after settling",
            spec.run_id,
            exc_info=exc,
        )
    if settled is RunStatus.COMPLETED and exc is None:
        logger.info(
            "Run adoption completed" if adoption else "Run completed",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
    if settled in (RunStatus.FAILED, RunStatus.CRASHED):
        msg = f"run {spec.run_id} ended {settled.value}"
        raise WorkflowFailedError(msg)
    return settled


def execute_run(run_id: uuid.UUID, *, adoption: bool) -> RunStatus | None:
    """Execute the run ``run_id`` to a settled status, the worker child's body.

    ``adoption`` resumes monitoring a job a dead worker already created,
    reading the console from the app-side log's size and replaying the event
    log in full onto ``apply_events``' idempotent upserts; it never calls
    ``prepare``, which truncates the console log being resumed.

    Returns the settled status (None when the row vanished). Raises
    `WorkflowFailedError` when the run ends FAILED or CRASHED, and re-raises
    `WorkerStopping` with the job left live.
    """
    with job_scope(run_id=run_id):
        spec = _load_spec(run_id)
        logger.info(
            "Run adoption started" if adoption else "Run started",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
        backend = _resolve_backend(spec.backend_id)
        return _supervise(spec, backend, adoption=adoption)


__all__ = [
    "BUSY_POLL_SECONDS",
    "LAUNCH_ATTEMPTS",
    "LAUNCH_RETRY_SECONDS",
    "MONITOR_INTERVAL",
    "TAIL_LIMIT",
    "MonitorResult",
    "PreparationError",
    "RunNotFoundError",
    "RunSpec",
    "WorkerStopping",
    "WorkflowFailedError",
    "deliver_stop",
    "execute_run",
    "finalize",
    "launch",
    "monitor",
    "prepare",
    "stop_arrived_while_deferred",
    "stop_deferred",
]
