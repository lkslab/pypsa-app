"""The one Prefect flow every run executes as, local or HPC alike.

One flow run is one app run: the flow-run id *is* ``Run.id``, so the flow
takes no parameters and loads its own row instead of being handed one. Local
and HPC runs alike execute through the same synchronous ``ComputeBackend``
seam (``services/runs/compute/``): ``prepare`` validates the workdir, ``launch``
creates the job, ``monitor`` polls its status and tails its console/events
streams onto ``run_jobs`` rows (``services/runs/record.py``) and the app-side
console log (``services/runs/storage.py``). Every status write goes through
the guarded ``transition`` (``services/runs/status.py``), so exactly one
writer wins and its callback fires once. ``finalize`` is the catch-all for
every other way the flow ends - a forced crash, a preparation failure, a
submit-time exception, Prefect's own cancellation.

The row is the command: a row settled by anyone else (a cancel, the
reconciler) means the job must stop, so the flow cancels it and lets the
final drain land instead of writing over the settled row.
"""

from __future__ import annotations

import logging
import time
import uuid  # noqa: TC003 Prefect resolves adopt_run_flow's parameter hint at runtime
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.context import FlowRunContext, get_run_context
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services.projects.workdir import exclude_app_dir, project_dir
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import (
    TRANSIENT_STATUSES,
    ComputeError,
    JobNotFoundError,
    compute_backend_for,
)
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
    from collections.abc import Iterator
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

# How long `monitor` waits for a job to report `exited` after the settled row
# made it ask for a stop. Matches runner's `_CANCEL_TIMEOUT` and slurm's
# `_CANCEL_POLL_TIMEOUT`.
_SETTLED_EXIT_TIMEOUT = 5.0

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


class _SettledElsewhereError(RuntimeError):
    """The row was settled by another writer (a cancel, the reconciler) before
    this flow launched, or while it waited for its slots or recorded its job."""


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

    A row already terminal when `create()` returns must not be resurrected
    into RUNNING: this raises `_SettledElsewhereError` and the caller's
    in-lease `finally` cancels the job it just created. A job that simply
    finished instantly is a fresh terminal transition, recorded normally.
    """
    status = backend.create(str(spec.run_id), _job_create(spec))
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before launch could record it"
            raise RunNotFoundError(msg)
        if run.status in TERMINAL_STATUSES:
            raise _SettledElsewhereError
        pending = apply_backend_status(db, run, status)
        db.commit()
    send_pending(pending)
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


@task(cache_policy=NO_CACHE)
def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
) -> JobStatusResponse:
    """Poll the job to completion, tailing its console and events streams.

    A row found terminal at the top of a tick was settled by someone else, so
    the job is asked to stop once and given `_SETTLED_EXIT_TIMEOUT` to report
    `exited`; the final drain still lands. Past that this returns the last
    status rather than polling forever.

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
            time.sleep(MONITOR_INTERVAL)
            continue

        consecutive_errors = 0
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            # Monitor's own terminal write is always followed by a return, so
            # a terminal row at load was written by someone else (or by
            # launch, for a job that exited at once, which needs no stop).
            settled_elsewhere = (
                run.status in TERMINAL_STATUSES and status.state != "exited"
            )
            if events_text:
                apply_events(db, run, parse_events(events_text))
            run.heartbeat_at = utcnow()
            pending = apply_backend_status(db, run, status)
            db.commit()
        send_pending(pending)

        if settled_elsewhere and stop_deadline is None:
            _best_effort_cancel(spec, backend)
            stop_deadline = time.monotonic() + _SETTLED_EXIT_TIMEOUT
        if status.state == "exited":
            return status
        if stop_deadline is not None and time.monotonic() >= stop_deadline:
            return status
        time.sleep(MONITOR_INTERVAL)


def _row_settled(run_id: uuid.UUID) -> bool:
    """True when the row is terminal or gone, i.e. someone else settled it."""
    with new_session() as db:
        status = db.scalar(select(Run.status).where(Run.id == run_id))
    return status is None or status in TERMINAL_STATUSES


def _acquire_or_take_over(spec: RunSpec, *, vm: bool, adoption: bool) -> uuid.UUID:
    """The lease id `_held_slots` should hold.

    A fresh run always acquires new slots, heartbeating on every wait so a
    run stuck behind its project's active run, or with no free VM slot,
    stays QUEUED and alive - `RUN_MAX_QUEUE_AGE` only punishes that once no
    worker is left to eventually pick it up (`services/runs/reconcile.py`). A
    row settled meanwhile ends the wait with `_SettledElsewhereError`.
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
) -> RunStatus | None:
    """Pull the run's outputs back and force the terminal snapshot.

    The catch-all terminal-and-callback site for every path that does not
    reach one on its own. The write is a guarded `transition`: when the row
    already settled (the flow's own monitor write, a cancel, the reconciler)
    it loses and changes nothing, and only the winner's callback fires.
    Returns the row's settled status, None if the row vanished.

    `backend.collect` runs on every path, first. A backend whose runs already
    execute at the hub answers with an empty result and no call, and one that
    pulls remote outputs back must do so whether the row already settled or
    not. Its `skipped_paths` and a pull failure's reason are written either
    way, a failure's detail appended to the settled reason with `"; "`.
    """
    try:
        collect_result = backend.collect(str(spec.run_id), str(spec.workdir), spec.pull)
        pull_failure: str | None = None
    except ComputeError as exc:
        logger.warning("Pull failed for run %s", spec.run_id, exc_info=True)
        collect_result = None
        pull_failure = exc.detail

    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return None
        won = transition(db, spec.run_id, status, reason=reason, exit_code=exit_code)
        if collect_result is not None:
            run.skipped_paths = collect_result.skipped_paths
        if pull_failure is not None:
            pull_reason = f"pull failed: {pull_failure}"
            run.status_reason = (
                f"{run.status_reason}; {pull_reason}"
                if run.status_reason
                else pull_reason
            )
        db.commit()
        settled = run.status
        pending = won.callback if won else None
    send_pending(pending)
    return settled


def _supervise(  # noqa: PLR0912, PLR0915 one flat body keeps the cancel bookkeeping in one place
    spec: RunSpec, backend: ComputeBackend, *, adoption: bool
) -> None:
    """The whole flow body once the spec is loaded and the backend resolved:
    the union of what `run_workflow_flow` and `adopt_run_flow` each drove
    separately before, keyed on whether this is a fresh launch or a resumed
    monitor over a job the run's own dead flow already created.

    Cancellation arrives as a BaseException Prefect raises inside the flow;
    it never reaches an `except Exception`, so CANCELLED is the default and
    the paths below that know better overwrite it. `finalize`'s guarded write
    is what actually protects a row someone else settled.

    Two locals carry the bookkeeping. `may_still_be_running` is True from the
    start for adoption and from right before `launch` for a fresh run, until
    monitor returns or the job is confirmed gone or given up on; the cancel
    inside `_held_slots`'s span lands before the project's lease is released,
    since both `ComputeBackend.cancel` implementations block until the job is
    terminal. `monitor_started` is True once the held-slots block is entered.

    Raises `WorkflowFailedError` when the row settles FAILED or CRASHED, so the
    flow run's state and the row's status tell the same story. An adoption
    failure before monitor starts propagates its own original exception
    untouched, with no cancel and no terminal write, leaving the row for the
    next reconcile pass - except a row settled elsewhere, where the job lives
    and must be stopped.
    """
    status = RunStatus.CANCELLED
    exit_code: int | None = None
    reason: str | None = None
    # Whether a fresh run's exception happened at or after the launch call,
    # versus still within preparation, is what tells REASON_SUBMIT_FAILED
    # from REASON_PREPARATION_FAILED apart in the catch-all below. Adoption's
    # own catch-all never consults this.
    reached_launch = False
    may_still_be_running = adoption
    monitor_started = False
    settled_elsewhere = False
    settled: RunStatus | None = None

    try:
        # Resolved once, up front, so `_held_slots` reuses this exact reading
        # instead of probing again. Inside the `try` so a raising `health()`
        # still reaches the `finally` below and settles the row as FAILED,
        # rather than leaving it for the reconciler to notice instead.
        vm = _backend_runtime(backend) == "microvm"
        if not adoption:
            prepare(spec)
            reached_launch = True
            ensure_run_limits_sync(
                slots=settings.run_vm_slots if vm else None,
                project_id=spec.project_id,
            )
        with _held_slots(spec, adoption=adoption, vm=vm):
            monitor_started = True
            try:
                if adoption:
                    job_status = monitor(
                        spec,
                        backend,
                        console_offset=storage.console_size(spec.run_id),
                        events_offset=0,
                    )
                else:
                    if _row_settled(spec.run_id):
                        raise _SettledElsewhereError
                    may_still_be_running = True
                    launch(spec, backend)
                    job_status = monitor(spec, backend)
            except (JobNotFoundError, _BackendUnreachableError):
                # Confirmed gone, or given up on as unreachable: nothing
                # left to try stopping.
                may_still_be_running = False
                raise
            else:
                may_still_be_running = False
            finally:
                if may_still_be_running:
                    _best_effort_cancel(spec, backend)
        status, exit_code, reason = _coarse_outcome(job_status)
        if status is RunStatus.COMPLETED:
            logger.info(
                "Run adoption flow completed" if adoption else "Run flow completed",
                extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
            )
    except _SettledElsewhereError:
        settled_elsewhere = True
    except PreparationError:
        status, reason = RunStatus.FAILED, REASON_PREPARATION_FAILED
        raise
    except JobNotFoundError:
        status, reason = RunStatus.CRASHED, REASON_JOB_UNKNOWN
    except _BackendUnreachableError:
        status, reason = RunStatus.CRASHED, REASON_BACKEND_UNREACHABLE
    except Exception:
        status = RunStatus.FAILED
        reason = (
            REASON_ADOPTION_FAILED
            if adoption
            else REASON_SUBMIT_FAILED
            if reached_launch
            else REASON_PREPARATION_FAILED
        )
        raise
    finally:
        # An adoption failure before the held-slots block was entered never
        # re-confirmed the job's liveness, so it must not cancel a job the
        # reconciler's probe just proved alive, nor force the row terminal:
        # the exception propagates bare and the stale heartbeat brings the
        # next reconcile pass back. A settled row is the exception, the job
        # lives and must stop. A fresh run settled before launch created
        # nothing, so there is nothing to cancel or pull.
        crash_bare = adoption and not monitor_started and not settled_elsewhere
        nothing_created = (
            settled_elsewhere and not adoption and not may_still_be_running
        )
        if not (crash_bare or nothing_created):
            if may_still_be_running:
                _best_effort_cancel(spec, backend)
            settled = finalize(spec, backend, status, exit_code, reason)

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
