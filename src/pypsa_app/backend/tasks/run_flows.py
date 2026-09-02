"""The Prefect flow a local-mode run executes as.

One flow run is one app run: the flow-run id *is* ``Run.id``, so the flow takes
no parameters and loads its own row. It prepares the project's workflow clone,
runs snakemake as a subprocess under pixi, streams its output into the Prefect
run logger, and writes the terminal snapshot back onto the row.

Run logs are never persisted in the app database. They live in Prefect, which
is what the log routes read.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from prefect import flow, get_run_logger
from prefect.context import FlowRunContext, get_run_context

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus, SnakedispatchBackend
from pypsa_app.backend.services.backend_registry import client_for_backend
from pypsa_app.backend.services.callback import (
    PendingCallback,
    pending_callback,
    send_pending,
)
from pypsa_app.backend.services.project_workdir import project_dir, snkmt_db_path
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES, apply_job_snapshot
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.settings import settings

# snkmt is a pure-stdlib query layer, so importing it costs nothing and needs
# none of the runs extra's dependencies.
from snakedispatch.snkmt import fetch_workflow_counts

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.snakedispatch import SnakedispatchClient

logger = logging.getLogger(__name__)

# The app's own directory, excluded from the clone so nothing the app writes
# can ever read as a user change to the workflow tree.
_EXCLUDED = ".pypsa-app/"

# The run row is inserted and committed by the API request that submitted this
# flow, which can still be in flight when a serve loop picks the flow up.
_LOAD_ATTEMPTS = 10
_LOAD_INTERVAL = 0.5

# How long a terminated process group gets before it is killed outright.
TERMINATE_GRACE = 10.0


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


class RunNotFoundError(RuntimeError):
    """There is no runnable row behind this flow run."""


class WorkflowFailedError(RuntimeError):
    """Snakemake exited nonzero, so the flow run failed with it."""


@dataclass(frozen=True)
class Workdir:
    """The prepared workflow clone a run executes in."""

    path: Path
    sha: str
    dirty: bool
    ref: str | None


@dataclass(frozen=True)
class RunSpec:
    """Everything the flow needs off the run row, read once and let go of.

    A run outlives any session it was loaded in: holding one open for the
    length of a snakemake run would pin a pooled connection for hours.
    """

    run_id: uuid.UUID
    project_id: uuid.UUID
    # The checkout the run executes in, and whether it is the user's own
    # (registered) directory rather than an app-provisioned clone.
    workdir: Path
    in_place: bool
    snkmt_db: Path
    workflow_url: str
    git_ref: str | None
    configfile: str | None
    snakemake_args: list[str]
    extra_files: dict[str, str]


def _git(cwd: Path, *args: str) -> str:
    """Run a git command in ``cwd``, raising PreparationError on failure."""
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or f"git {args[0] if args else ''} failed"
        msg = f"git {' '.join(args)} failed: {detail}"
        raise PreparationError(msg)
    return result.stdout


def _user_dirty(status: str) -> bool:
    """True when porcelain output shows any change.

    The app's own files live under the git-excluded ``.pypsa-app/``, so
    whatever git reports is the user's.
    """
    return bool(status.strip())


def _exclude_app_files(clone_dir: Path) -> None:
    """Keep the app's own directory out of the clone's git status."""
    exclude = clone_dir / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    if _EXCLUDED not in lines:
        lines.append(_EXCLUDED)
        exclude.write_text("\n".join(lines) + "\n")


def _prepare_workdir(spec: RunSpec) -> Workdir:
    """Clone or reuse the project's workflow checkout and report what it holds.

    A registered project's directory runs as-is: no clone, no checkout, HEAD
    recorded and nothing in the tree touched. A provisioned clone is bound to
    the URL it came from: a project whose workflow moved is a preparation
    failure, not a silent re-clone over someone's work tree. Checking out a
    ref refuses to run over local modifications.
    """
    clone_dir = spec.workdir

    if spec.in_place:
        if not (clone_dir / ".git").is_dir():
            msg = f"project directory is not a git repository: {clone_dir}"
            raise PreparationError(msg)
        _exclude_app_files(clone_dir)
        sha = _git(clone_dir, "rev-parse", "HEAD").strip()
        dirty = _user_dirty(_git(clone_dir, "status", "--porcelain"))
        return Workdir(path=clone_dir, sha=sha, dirty=dirty, ref=None)

    clone_dir.parent.mkdir(parents=True, exist_ok=True)
    if not (clone_dir / ".git").is_dir():
        if clone_dir.is_dir() and any(clone_dir.iterdir()):
            msg = f"project workdir {clone_dir} exists but is not a git repository"
            raise PreparationError(msg)
        logger.info("Cloning %s into %s", spec.workflow_url, clone_dir)
        _git(clone_dir.parent, "clone", spec.workflow_url, str(clone_dir))
    else:
        origin = _git(clone_dir, "remote", "get-url", "origin").strip()
        if origin != spec.workflow_url:
            msg = (
                f"project workdir is bound to origin {origin}, "
                f"cannot run {spec.workflow_url}"
            )
            raise PreparationError(msg)

    _exclude_app_files(clone_dir)

    git_ref = spec.git_ref
    if git_ref is not None:
        if _user_dirty(_git(clone_dir, "status", "--porcelain")):
            msg = f"workdir has local changes; cannot check out '{git_ref}'"
            raise PreparationError(msg)
        _git(clone_dir, "fetch", "origin", git_ref)
        _git(clone_dir, "checkout", "--detach", "FETCH_HEAD")

    sha = _git(clone_dir, "rev-parse", "HEAD").strip()
    dirty = _user_dirty(_git(clone_dir, "status", "--porcelain"))
    return Workdir(path=clone_dir, sha=sha, dirty=dirty, ref=git_ref)


def _now() -> datetime:
    """Naive UTC, matching every other timestamp column in the schema."""
    return datetime.now(UTC).replace(tzinfo=None)


def _bump_heartbeat(run_id: uuid.UUID) -> None:
    """Mark the run as still alive, for the reconcile poller's dead-worker check.

    Best-effort and exception-proof: a bump is a liveness signal, not part of
    the run's own result, so a failure here (a DB blip, a row that vanished)
    must never take the run down with it.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                run.heartbeat_at = _now()
                db.commit()
    except Exception:  # noqa: BLE001 a bump failure must never affect the run
        logger.warning("Failed to bump heartbeat for run %s", run_id, exc_info=True)


def _flow_run_id() -> uuid.UUID:
    """This flow run's id, which is also the id of the run it executes."""
    context = get_run_context()
    flow_run = context.flow_run if isinstance(context, FlowRunContext) else None
    if flow_run is None:
        msg = "run-workflow-local must execute inside a flow run"
        raise RuntimeError(msg)
    return flow_run.id


def _load_spec(run_id: uuid.UUID) -> RunSpec:
    """Read the run row, waiting out the submitting request's commit."""
    for attempt in range(_LOAD_ATTEMPTS):
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                return _spec_from(db, run)
        if attempt < _LOAD_ATTEMPTS - 1:
            time.sleep(_LOAD_INTERVAL)
    msg = f"no run row for flow run {run_id}"
    raise RunNotFoundError(msg)


def _spec_from(db: Session, run: Run) -> RunSpec:
    """Flatten a run and its project into the values the flow works from."""
    project = db.get(Project, run.project_id) if run.project_id else None
    if project is None:
        msg = f"run {run.id} has no project to execute in"
        raise RunNotFoundError(msg)
    in_place = project.path is not None
    return RunSpec(
        run_id=run.id,
        project_id=project.id,
        workdir=project_dir(project),
        in_place=in_place,
        snkmt_db=snkmt_db_path(project),
        workflow_url=run.workflow,
        # A run executes the tree as the project pinned it; the row's own ref
        # only ever repeats that pin. A registered directory runs as-is, so
        # its registration ref is never checked out.
        git_ref=None if in_place else (run.git_ref or project.workflow_ref),
        configfile=run.configfile,
        snakemake_args=list(run.snakemake_args or []),
        extra_files=dict(run.extra_files or {}),
    )


def _write_extra_files(workdir: Path, extra_files: dict[str, str]) -> None:
    """Materialize the run's inline files inside the workdir."""
    for rel_path, content in extra_files.items():
        path = workdir / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def _mark_running(spec: RunSpec, workdir: Workdir) -> bool:
    """Publish that execution started. False when the row is already terminal.

    A row already CANCELLED by the cancel route, or CRASHED by the reconcile
    poller's dead-worker check, must never be resurrected into RUNNING with
    snakemake then actually launched on top of whatever it already settled as.
    """
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None or run.status in TERMINAL_STATUSES:
            return False
        run.status = RunStatus.RUNNING
        run.started_at = _now()
        run.git_ref = spec.git_ref
        run.git_sha = workdir.sha
        run.git_dirty = workdir.dirty
        db.commit()
        return True


# How often the local flow's heartbeat thread bumps the row while snakemake
# runs. The main thread is blocked streaming the subprocess's stdout for the
# run's whole duration, so nothing else in this flow can bump it.
_LOCAL_HEARTBEAT_INTERVAL = 15.0


def _heartbeat_loop(run_id: uuid.UUID, stop: threading.Event) -> None:
    """Bump the run's heartbeat until told to stop.

    Bumps once unconditionally before ever checking ``stop``, so a run whose
    execution finishes (and whose caller calls ``stop.set()``) before the OS
    ever schedules this thread still gets at least one heartbeat, rather than
    the thread finding ``stop`` already set and exiting having done nothing.
    """
    while True:
        _bump_heartbeat(run_id)
        if stop.wait(_LOCAL_HEARTBEAT_INTERVAL):
            return


def _reset_snkmt_db(db_path: Path) -> None:
    """Drop the previous run's snkmt database so its counts cannot be read."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)


def _read_counts(db_path: Path) -> tuple[int, int] | None:
    """(total, finished) from the snkmt database, or None when unreadable.

    A run that never produced a database, or produced a half-written one, is
    still a run with an exit code; the counts are simply unknown.
    """
    if not db_path.is_file():
        return None
    try:
        return fetch_workflow_counts(db_path)
    except (sqlite3.Error, OSError):
        logger.warning("Could not read snkmt counts from %s", db_path, exc_info=True)
        return None


def _finalize(
    spec: RunSpec,
    status: RunStatus,
    exit_code: int | None,
    db_path: Path,
    *,
    counts_valid: bool,
) -> None:
    """Write the terminal snapshot, and pin the project's ground truth once.

    ``counts_valid`` is False for a run that failed before ``_reset_snkmt_db``
    ever ran (e.g. workdir preparation failed): the database at ``db_path``
    would still be whatever the project's previous run left behind, and
    reading it would paint that predecessor's counts onto this run's row.

    ``status`` is always terminal, so a fresh transition is exactly a row that
    was not already terminal — the same test the reconcile poller and
    cancel_run use. Guarding the write on it (rather than applying it
    unconditionally) is what keeps a route-cancelled row from getting
    clobbered back to whatever this flow finished with, and the callback from
    firing a second time once this finally runs.
    """
    counts = _read_counts(db_path) if counts_valid else None
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return
        fresh_terminal = run.status not in TERMINAL_STATUSES
        if fresh_terminal:
            run.status = status
            run.exit_code = exit_code
            run.completed_at = _now()
            if counts is not None:
                run.total_job_count, run.jobs_finished = counts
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


def _snkmt_logger_args(workdir: Path, env: dict[str, str], db_path: Path) -> list[str]:
    """Snakemake's snkmt logger flags, when the workflow env provides it."""
    probe = subprocess.run(  # noqa: S603
        [
            settings.pixi_path,
            "run",
            "python",
            "-c",
            "import snakemake_logger_plugin_snkmt",
        ],
        cwd=workdir,
        env=env,
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        logger.info("Workflow env has no snkmt logger; running without job counts")
        return []
    return ["--logger", "snkmt", "--logger-snkmt-db", str(db_path)]


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    """Signal the whole process group snakemake was started in."""
    # start_new_session makes the child its own group leader, so its pid is
    # the group id and every process it spawned is a member.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


def _terminate_group(proc: subprocess.Popen[str]) -> None:
    """Leave no process behind: SIGTERM, a grace period, then SIGKILL.

    Called from a ``finally``, so it also covers the cancellation signal
    Prefect raises inside the flow.
    """
    if proc.poll() is not None:
        return
    _signal_group(proc, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=TERMINATE_GRACE)
    _signal_group(proc, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=TERMINATE_GRACE)


def _stream_output(proc: subprocess.Popen[str]) -> None:
    """Forward the workflow's output into the Prefect run logger, line by line."""
    run_logger = get_run_logger()
    if proc.stdout is None:
        return
    with proc.stdout:
        for line in proc.stdout:
            run_logger.info(line.rstrip("\n"))


def _execute(spec: RunSpec, workdir: Path, db_path: Path) -> int:
    """Run snakemake to completion and return its exit code."""
    # A copy, so per-run variables can be layered on here once the run row
    # carries any; today a local run inherits the server's environment.
    env = {**os.environ}
    args = [
        settings.pixi_path,
        "run",
        "snakemake",
        *_snkmt_logger_args(workdir, env, db_path),
    ]
    if spec.configfile:
        args += ["--configfile", spec.configfile]
    args += spec.snakemake_args

    proc = subprocess.Popen(  # noqa: S603
        args,
        cwd=workdir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
        env=env,
    )
    try:
        _stream_output(proc)
        return proc.wait()
    finally:
        _terminate_group(proc)


@flow(name="run-workflow-local")
def run_workflow_local_flow() -> None:
    """Execute the run whose id is this flow run's id.

    Raises when the workflow does, so the flow run's state and the row's status
    tell the same story.
    """
    spec = _load_spec(_flow_run_id())
    # First write after the row loads: a clone that takes minutes, or a row
    # that sat QUEUED past the worker's own pickup, must not read as
    # heartbeat-less to the reconcile poller before this flow ever reaches
    # _mark_running.
    _bump_heartbeat(spec.run_id)
    db_path = spec.snkmt_db

    exit_code: int | None = None
    # Cancellation arrives as a BaseException Prefect raises inside the flow;
    # it never reaches an `except Exception`, so CANCELLED is the default and
    # the paths that know better overwrite it.
    status = RunStatus.CANCELLED
    # True once _reset_snkmt_db has run: only from that point on does
    # db_path hold this run's own data rather than its predecessor's.
    counts_valid = False

    # Started here, before _prepare_workdir, so a slow clone is covered too —
    # not just execution. The row already got its first bump above; this
    # thread keeps it fresh for everything from here on.
    heartbeat_stop = threading.Event()
    heartbeat_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(spec.run_id, heartbeat_stop),
        daemon=True,
    )
    heartbeat_thread.start()
    try:
        workdir = _prepare_workdir(spec)
        _write_extra_files(workdir.path, spec.extra_files)
        if not _mark_running(spec, workdir):
            # The row already settled — a route cancel or the reconcile
            # poller's dead-worker check — before this flow got here. Leave
            # it exactly as it is: no snakemake launch, no callback.
            return
        _reset_snkmt_db(db_path)
        counts_valid = True
        exit_code = _execute(spec, workdir.path, db_path)
        status = RunStatus.COMPLETED if exit_code == 0 else RunStatus.FAILED
    except Exception:
        status = RunStatus.FAILED
        raise
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5.0)
        _finalize(spec, status, exit_code, db_path, counts_valid=counts_valid)

    if exit_code != 0:
        msg = f"snakemake exited with code {exit_code}"
        raise WorkflowFailedError(msg)


# --- run-workflow-snakedispatch: the HPC wrapper flow -----------------------
#
# Same one-flow-run-is-one-run shape as the local flow above, but execution
# itself happens remotely: this flow only submits to Snakedispatch and polls
# it, so it is cheap enough that many can run at once
# (PYPSA_RUN_CONCURRENCY bounds the worker's slots for them).

# How long the poll loop sleeps between two checks of the remote job. A
# module constant rather than a settings field: nothing outside tests needs
# to change it, and a test shrinks it with a plain monkeypatch.
_HPC_POLL_INTERVAL = 5.0

# How many *consecutive* transient Snakedispatch errors the poll loop tolerates
# before giving up on the job as unreachable rather than polling it forever.
# At the default interval that is ~10 minutes — long enough to ride out a
# Snakedispatch redeploy or restart, short enough not to poll a lost job forever.
_MAX_CONSECUTIVE_POLL_ERRORS = 120


@dataclass(frozen=True)
class HpcRunSpec:
    """Everything the wrapper flow needs off the run row to submit and poll it."""

    run_id: uuid.UUID
    backend_id: uuid.UUID
    project_id: uuid.UUID
    workflow: str
    configfile: str | None
    # None (rather than an empty container), same as the Run columns
    # themselves: _submit_payload drops absent keys, and coercing an unset
    # field to `[]`/`{}` here would defeat that.
    snakemake_args: list[str] | None
    extra_files: dict[str, str] | None


def _hpc_spec_from(run: Run) -> HpcRunSpec:
    """Flatten a run row into what the flow needs, or refuse to run it."""
    if run.backend_id is None or run.project_id is None:
        msg = f"run {run.id} has no backend or project to submit to"
        raise RunNotFoundError(msg)
    return HpcRunSpec(
        run_id=run.id,
        backend_id=run.backend_id,
        project_id=run.project_id,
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
    """The Snakedispatch submit payload, built from the row.

    No ``env_vars`` key: the route rejects it at creation for every backend
    (``Run`` has no column to read it back from), so it never reaches here.
    """
    payload: dict[str, Any] = {
        "workflow": spec.workflow,
        "workdir_key": str(spec.project_id),
        "configfile": spec.configfile,
        "snakemake_args": spec.snakemake_args,
        "extra_files": spec.extra_files,
    }
    return {k: v for k, v in payload.items() if v is not None}


def _mark_submitted(
    spec: HpcRunSpec, job_id: uuid.UUID, result: dict[str, Any]
) -> RunStatus:
    """Record the freshly submitted job id and its first snapshot.

    Snakedispatch can report a job already terminal on submission (see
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
        fresh_terminal = apply_job_snapshot(run, result)
        db.commit()
        if fresh_terminal:
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status


def _mark_crashed(spec: HpcRunSpec, reason: str) -> RunStatus:
    """Force the row CRASHED: the remote job is presumed lost, not cancelled.

    Used when Snakedispatch reports the job outright gone (404) or after too
    many consecutive transient poll errors to keep waiting it out. No remote
    cancel call: a 404'd job has nothing left to cancel, and a job merely
    unreachable behind a flaky backend should not also be asked to cancel
    itself on top of being given up on locally.
    """
    logger.warning("Run %s: %s; marking CRASHED", spec.run_id, reason)
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return RunStatus.CRASHED
        if run.status not in TERMINAL_STATUSES:
            run.status = RunStatus.CRASHED
            run.completed_at = _now()
            db.commit()
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status


def _poll_job(
    spec: HpcRunSpec, client: SnakedispatchClient, job_id: uuid.UUID
) -> RunStatus | None:
    """One poll. None means a transient error the caller should just retry.

    The job is fetched before the session opens, so a slow or unreachable
    Snakedispatch never pins a pooled DB connection across the network call.

    A mid-poll network blip (a Snakedispatch restart, a timeout) must never
    read as "the job is gone" and cancel a perfectly healthy, hours-long HPC
    job. Only a 404 — Snakedispatch itself reporting the job unknown — is
    treated as the job genuinely lost, and that reads as CRASHED, not
    CANCELLED: nobody cancelled it.

    Every tick that reaches this point bumps the row's heartbeat, folded into
    whatever commit the tick already makes: the snapshot's own commit below on
    a successful poll, or a dedicated one here when the poll itself failed
    transiently and nothing else changed.
    """
    try:
        job = client.get_job(str(job_id))
    except SnakedispatchError as exc:
        if exc.status_code == 404:  # noqa: PLR2004
            return _mark_crashed(spec, "Snakedispatch reports the job unknown (404)")
        logger.warning(
            "Transient error polling run %s on Snakedispatch: %s",
            spec.run_id,
            exc.detail,
        )
        _bump_heartbeat(spec.run_id)
        return None

    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished mid-poll"
            raise RunNotFoundError(msg)
        run.heartbeat_at = _now()
        fresh_terminal = apply_job_snapshot(run, job)
        db.commit()
        if fresh_terminal:
            pending = pending_callback(run)
        status = run.status
    if pending:
        send_pending(pending)
    return status


def _finalize_non_terminal_row(
    spec: HpcRunSpec,
    client: SnakedispatchClient | None,
    job_id: uuid.UUID | None,
    status: RunStatus,
) -> None:
    """Force the row terminal, best-effort cancelling any job we did obtain.

    Called from the flow's ``finally`` only when the poll loop never itself
    wrote a terminal status: a submit-time exception (``status`` is FAILED by
    then), or Prefect's own cancellation (``status`` is whatever the last
    poll saw, which is why it is re-checked here rather than trusted as-is).
    ``client``/``job_id`` are still None when the exception struck before
    ``submit_job`` ever ran, in which case there is no remote job to cancel.
    A Snakedispatch error cancelling here must never mask whatever exception
    is already propagating out of the flow.

    The ``run.status not in TERMINAL_STATUSES`` check gates the callback too:
    if cancel_run already settled and notified for this row (the common case
    for a route-initiated cancellation racing this same ``finally``), the
    fresh read here sees it already terminal and this fires nothing.
    """
    final_status = status if status in TERMINAL_STATUSES else RunStatus.CANCELLED
    if client is not None and job_id is not None:
        with contextlib.suppress(SnakedispatchError):
            client.cancel_job(str(job_id))
    pending: PendingCallback | None = None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None and run.status not in TERMINAL_STATUSES:
            run.status = final_status
            run.completed_at = _now()
            db.commit()
            pending = pending_callback(run)
    if pending:
        send_pending(pending)


@flow(name="run-workflow-snakedispatch")
def run_workflow_snakedispatch_flow() -> None:
    """Submit the run whose id is this flow run's id, then poll it to completion.

    Raises when the remote job ends FAILED or CRASHED, so the flow run's state
    and the row's status tell the same story. The row always reaches a
    terminal status by the time this returns or raises: the ``finally``
    forces it FAILED for a submit-time exception, or CANCELLED for Prefect's
    own cancellation (a BaseException that never reaches ``except Exception``),
    best-effort cancelling any remote job that was actually obtained.
    """
    spec = _load_hpc_spec(_flow_run_id())
    # First write after the row loads: without this, a row that sat QUEUED
    # past the worker's own pickup, or a slow first submit call, has no
    # heartbeat at all until the poll loop's first tick — the same
    # heartbeat-less gap the local flow closes above.
    _bump_heartbeat(spec.run_id)

    client: SnakedispatchClient | None = None
    job_id: uuid.UUID | None = None
    # The default a cancellation mid-flight leaves behind; the paths that
    # know better overwrite it (mirrors run_workflow_local_flow).
    status = RunStatus.CANCELLED
    terminal = False
    consecutive_errors = 0

    try:
        client = _resolve_client(spec.backend_id)
        result = client.submit_job(_submit_payload(spec))
        job_id = uuid.UUID(result["job_id"])
        status = _mark_submitted(spec, job_id, result)
        terminal = status in TERMINAL_STATUSES

        while not terminal:
            time.sleep(_HPC_POLL_INTERVAL)
            polled = _poll_job(spec, client, job_id)
            if polled is None:
                consecutive_errors += 1
                if consecutive_errors < _MAX_CONSECUTIVE_POLL_ERRORS:
                    continue
                polled = _mark_crashed(
                    spec,
                    f"{consecutive_errors} consecutive Snakedispatch poll errors",
                )
            else:
                consecutive_errors = 0
            status = polled
            terminal = status in TERMINAL_STATUSES
    except Exception:
        status = RunStatus.FAILED
        raise
    finally:
        if not terminal:
            _finalize_non_terminal_row(spec, client, job_id, status)

    if status in (RunStatus.FAILED, RunStatus.CRASHED):
        msg = f"Snakedispatch job {job_id} ended with status {status}"
        raise WorkflowFailedError(msg)


__all__ = ["run_workflow_local_flow", "run_workflow_snakedispatch_flow"]
