"""The Prefect flow an HPC-backed run executes as: run-workflow-snakedispatch.

Same one-flow-run-is-one-run shape as ``run_local.py``'s flow, but execution
itself happens remotely: this flow only submits to Snakedispatch and polls
it, so it is cheap enough that many can run at once (the run_concurrency
setting bounds the worker's slots for them).
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prefect import flow

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, SnakedispatchBackend, utcnow
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services.backend_registry import client_for_backend
from pypsa_app.backend.services.callback import (
    PendingCallback,
    pending_callback,
    send_pending,
)
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_SUBMIT_FAILED,
    TERMINAL_STATUSES,
    apply_launcher_status,
    apply_progress,
    bump_heartbeat,
)
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.run_flows import (
    _LOAD_ATTEMPTS,
    _LOAD_INTERVAL,
    RunNotFoundError,
    WorkflowFailedError,
    _flow_run_id,
)
from snakedispatch.events import latest_progress, parse_events

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from pypsa_app.backend.services.snakedispatch import SnakedispatchClient

logger = logging.getLogger(__name__)

# How long the poll loop sleeps between two checks of the remote job. A
# module constant rather than a settings field: nothing outside tests needs
# to change it, and a test shrinks it with a plain monkeypatch.
_HPC_POLL_INTERVAL = 5.0

# How many *consecutive* transient Snakedispatch errors the poll loop tolerates
# before giving up on the job as unreachable rather than polling it forever.
# At the default interval that is ~10 minutes, long enough to ride out a
# Snakedispatch redeploy or restart, short enough not to poll a lost job forever.
_MAX_CONSECUTIVE_POLL_ERRORS = 120


@dataclass(frozen=True)
class HpcRunSpec:
    """Everything the wrapper flow needs off the run row to submit and poll it."""

    run_id: uuid.UUID
    backend_id: uuid.UUID
    workdir: Path
    workflow: str
    configfile: str | None
    # None (rather than an empty container), same as the Run columns
    # themselves: _submit_payload drops absent keys, and coercing an unset
    # field to `[]`/`{}` here would defeat that.
    snakemake_args: list[str] | None
    extra_files: dict[str, str] | None


def _hpc_spec_from(run: Run) -> HpcRunSpec:
    """Flatten a run row into what the flow needs, or refuse to run it."""
    if run.backend_id is None or run.project_id is None or run.project is None:
        msg = f"run {run.id} has no backend or project to submit to"
        raise RunNotFoundError(msg)
    return HpcRunSpec(
        run_id=run.id,
        backend_id=run.backend_id,
        workdir=project_dir(run.project),
        workflow=run.workflow,
        configfile=run.configfile,
        snakemake_args=run.snakemake_args,
        extra_files=run.extra_files,
    )


def _load_hpc_spec(run_id: uuid.UUID) -> HpcRunSpec:
    """Read the run row, waiting out the submitting request's commit."""
    for attempt in range(_LOAD_ATTEMPTS):
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                return _hpc_spec_from(run)
        if attempt < _LOAD_ATTEMPTS - 1:
            time.sleep(_LOAD_INTERVAL)
    msg = f"no run row for flow run {run_id}"
    raise RunNotFoundError(msg)


def _resolve_client(backend_id: uuid.UUID) -> SnakedispatchClient:
    """The Snakedispatch client for a run's backend, built straight from its row.

    A task worker has no populated ``backend_registry`` (that is filled by the
    API's lifespan), so this loads the row itself and goes through
    ``client_for_backend`` rather than the registry.
    """
    with new_session() as db:
        backend = db.get(SnakedispatchBackend, backend_id)
    if backend is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    client = client_for_backend(backend)
    if client is None:
        msg = f"backend {backend_id} has no Snakedispatch client"
        raise RunNotFoundError(msg)
    return client


def _submit_payload(spec: HpcRunSpec) -> dict[str, Any]:
    """The launcher's ``JobCreate`` payload, built from the row.

    No ``workflow`` key. The launcher executes an existing git checkout in
    place (``spec.workdir``) rather than cloning one, so the workflow URL
    never leaves the app.
    """
    payload: dict[str, Any] = {
        "workdir_path": str(spec.workdir),
        "configfile": spec.configfile,
        "snakemake_args": spec.snakemake_args,
        "extra_files": spec.extra_files,
    }
    return {k: v for k, v in payload.items() if v is not None}


def _mark_submitted(
    spec: HpcRunSpec, job_id: uuid.UUID, result: dict[str, Any]
) -> RunStatus:
    """Record the freshly submitted job id and its first status.

    The launcher can report a job already terminal on submission (see
    ``test_completed_at_submit_skips_the_poll_loop``), so this is a real fresh-
    terminal site, not just the poll loop.
    """
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before it could record its job id"
            raise RunNotFoundError(msg)
        run.snakedispatch_job_id = job_id
        fresh_terminal = apply_launcher_status(run, result)
        db.commit()
        if fresh_terminal:
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status


def _mark_crashed(spec: HpcRunSpec, reason: str, *, status_reason: str) -> RunStatus:
    """Force the row CRASHED, the remote job is presumed lost, not cancelled.

    Used when Snakedispatch reports the job outright gone (404) or after too
    many consecutive transient poll errors to keep waiting it out. No remote
    cancel call happens here. A 404'd job has nothing left to cancel, and a
    job merely unreachable behind a flaky backend should not also be asked
    to cancel itself on top of being given up on locally.

    ``reason`` is the log detail. ``status_reason`` is the client-facing
    ``REASON_*`` string written onto the row, only on the same fresh-terminal
    write that forces the status.
    """
    logger.warning("Run %s: %s; marking CRASHED", spec.run_id, reason)
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return RunStatus.CRASHED
        if run.status not in TERMINAL_STATUSES:
            run.status = RunStatus.CRASHED
            run.status_reason = status_reason
            run.completed_at = utcnow()
            db.commit()
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status


def _tail_progress_once(
    spec: HpcRunSpec, client: SnakedispatchClient, job_id: uuid.UUID
) -> None:
    """Tail the job's events stream once and fold any progress into the row.

    Only for the terminal-at-submit path: when ``create_job`` itself reports
    a terminal status, the poll loop never runs, so nothing else ever tails
    the events stream, and ``total_job_count``/``jobs_finished`` would
    otherwise stay unset even for a run that fully executed before the
    submit request returned. Mirrors ``_poll_job``'s own tail-and-fold: a
    tail failure is logged and skipped, never allowed to fail the submit.
    """
    try:
        chunk = client.tail(str(job_id), str(spec.workdir), "events", 0)
        progress = latest_progress(parse_events(chunk["data"]))
    except SnakedispatchError:
        logger.warning(
            "Tail failed for run %s; skipping terminal-at-submit progress",
            spec.run_id,
            exc_info=True,
        )
        return
    if progress is None:
        return
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None:
            apply_progress(run, *progress)
            db.commit()


def _poll_job(
    spec: HpcRunSpec,
    client: SnakedispatchClient,
    job_id: uuid.UUID,
    events_offset: int,
) -> tuple[RunStatus | None, int]:
    """One poll. A None status means a transient error the caller should
    just retry. The offset always carries forward for the caller's next call.

    The job is fetched before the session opens, so a slow or unreachable
    Snakedispatch never pins a pooled DB connection across the network call.

    A mid-poll network blip (a Snakedispatch restart, a timeout) must never
    read as the job being gone and cancel a perfectly healthy, hours-long
    HPC job. Only a 404, Snakedispatch itself reporting the job unknown, is
    treated as the job genuinely lost, and that reads as CRASHED, not
    CANCELLED, since nobody cancelled it.

    Once the job status itself is in hand, this also tails the job's events
    stream from ``events_offset``, never from 0 since that would re-read
    the whole log every tick, and folds any fresh progress into the same
    commit. A tail failure is logged and skipped, it must never fail the
    tick or the job status this poll already obtained.

    Every tick that reaches this point bumps the row's heartbeat, folded
    into whatever commit the tick already makes, the snapshot's own commit
    below on a successful poll, or a dedicated one here when the poll
    itself failed transiently and nothing else changed.
    """
    try:
        job = client.get_job(str(job_id), str(spec.workdir))
    except SnakedispatchError as exc:
        if exc.status_code == 404:  # noqa: PLR2004
            status = _mark_crashed(
                spec,
                "Snakedispatch reports the job unknown (404)",
                status_reason=REASON_JOB_UNKNOWN,
            )
            return status, events_offset
        logger.warning(
            "Transient error polling run %s on Snakedispatch: %s",
            spec.run_id,
            exc.detail,
        )
        bump_heartbeat(spec.run_id)
        return None, events_offset

    next_offset = events_offset
    progress: tuple[int, int] | None = None
    try:
        chunk = client.tail(str(job_id), str(spec.workdir), "events", events_offset)
        next_offset = chunk["next_offset"]
        progress = latest_progress(parse_events(chunk["data"]))
    except SnakedispatchError:
        logger.warning(
            "Tail failed for run %s; skipping progress this tick",
            spec.run_id,
            exc_info=True,
        )

    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished mid-poll"
            raise RunNotFoundError(msg)
        run.heartbeat_at = utcnow()
        fresh_terminal = apply_launcher_status(run, job)
        if progress is not None:
            apply_progress(run, *progress)
        db.commit()
        if fresh_terminal:
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status, next_offset


def _finalize_non_terminal_row(
    spec: HpcRunSpec,
    client: SnakedispatchClient | None,
    job_id: uuid.UUID | None,
    status: RunStatus,
    *,
    status_reason: str | None,
) -> None:
    """Force the row terminal, best-effort cancelling any job we did obtain.

    Called from the flow's ``finally`` only when the poll loop never itself
    wrote a terminal status, a submit-time exception (``status`` is FAILED by
    then), or Prefect's own cancellation (``status`` is whatever the last
    poll saw, which is why it is re-checked here rather than trusted as-is).
    ``client``/``job_id`` are still None when the exception struck before
    ``create_job`` ever ran, in which case there is no remote job to cancel.
    A Snakedispatch error cancelling here must never mask whatever exception
    is already propagating out of the flow.

    ``status_reason`` is the client-facing ``REASON_*`` string for a
    submit-time exception, or None for Prefect's own cancellation. Never
    re-derived once a row has already settled.

    The ``run.status not in TERMINAL_STATUSES`` check gates the callback too.
    If cancel_run already settled and notified for this row (the common case
    for a route-initiated cancellation racing this same ``finally``), the
    fresh read here sees it already terminal and this fires nothing.
    """
    final_status = status if status in TERMINAL_STATUSES else RunStatus.CANCELLED
    if client is not None and job_id is not None:
        with contextlib.suppress(SnakedispatchError):
            client.cancel_job(str(job_id), str(spec.workdir))
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None and run.status not in TERMINAL_STATUSES:
            run.status = final_status
            run.status_reason = status_reason
            run.completed_at = utcnow()
            db.commit()
            pending = pending_callback(run)
    if pending:
        send_pending(pending)


@flow(name="run-workflow-snakedispatch")
def run_workflow_snakedispatch_flow() -> None:
    """Submit the run whose id is this flow run's id, then poll it to completion.

    Raises when the remote job ends FAILED or CRASHED, so the flow run's state
    and the row's status tell the same story. The row always reaches a
    terminal status by the time this returns or raises. The ``finally``
    forces it FAILED for a submit-time exception, or CANCELLED for Prefect's
    own cancellation (a BaseException that never reaches ``except Exception``),
    best-effort cancelling any remote job that was actually obtained.
    """
    run_id = _flow_run_id()
    with bound(run_id=run_id):
        # A fresh subprocess per flow run never ran configure_logging, so
        # nothing app-side would otherwise be correlated or formatted.
        configure_logging(settings.resolved_log_format)
        spec = _load_hpc_spec(run_id)
        logger.info(
            "Run flow started",
            extra={"workflow": spec.workflow, "configfile": spec.configfile},
        )
        # First write after the row loads. Without this, a row that sat
        # QUEUED past the worker's own pickup, or a slow first submit call,
        # has no heartbeat at all until the poll loop's first tick, the same
        # heartbeat-less gap the local flow closes above.
        bump_heartbeat(spec.run_id)

        client: SnakedispatchClient | None = None
        job_id: uuid.UUID | None = None
        # The default a cancellation mid-flight leaves behind. The paths that
        # know better overwrite it (mirrors run_workflow_local_flow).
        status = RunStatus.CANCELLED
        # The client-facing reason for a status this flow itself forces.
        # Stays None for a status Snakedispatch reported on its own, or a
        # cancellation.
        status_reason: str | None = None
        terminal = False
        consecutive_errors = 0
        # Carried across ticks so each tail starts where the last one left
        # off, never re-reading the whole events stream from 0.
        events_offset = 0

        try:
            client = _resolve_client(spec.backend_id)
            # The launcher is stateless and keyed by whatever job id the
            # caller picks (idempotent PUT), so the run's own id doubles as
            # its job id rather than one minted by the launcher. A retried
            # submit call for the same run always lands on the same job.
            # Only assigned once ``create_job`` itself succeeds, so a
            # submit-time exception leaves ``job_id`` None and the ``finally``
            # below knows there is no remote job to cancel.
            result = client.create_job(str(spec.run_id), _submit_payload(spec))
            job_id = spec.run_id
            status = _mark_submitted(spec, job_id, result)
            terminal = status in TERMINAL_STATUSES
            if terminal:
                _tail_progress_once(spec, client, job_id)

            while not terminal:
                time.sleep(_HPC_POLL_INTERVAL)
                polled, events_offset = _poll_job(spec, client, job_id, events_offset)
                if polled is None:
                    consecutive_errors += 1
                    if consecutive_errors < _MAX_CONSECUTIVE_POLL_ERRORS:
                        continue
                    polled = _mark_crashed(
                        spec,
                        f"{consecutive_errors} consecutive Snakedispatch poll errors",
                        status_reason=REASON_BACKEND_UNREACHABLE,
                    )
                else:
                    consecutive_errors = 0
                status = polled
                terminal = status in TERMINAL_STATUSES
            if status == RunStatus.COMPLETED:
                logger.info(
                    "Run flow completed",
                    extra={"workflow": spec.workflow, "configfile": spec.configfile},
                )
        except Exception:
            status = RunStatus.FAILED
            status_reason = REASON_SUBMIT_FAILED
            raise
        finally:
            if not terminal:
                _finalize_non_terminal_row(
                    spec, client, job_id, status, status_reason=status_reason
                )

        if status in (RunStatus.FAILED, RunStatus.CRASHED):
            msg = f"Snakedispatch job {job_id} ended with status {status}"
            raise WorkflowFailedError(msg)


__all__ = ["run_workflow_snakedispatch_flow"]
