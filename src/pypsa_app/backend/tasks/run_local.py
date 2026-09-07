"""The Prefect flow a local-mode run executes as.

One flow run is one app run: the flow-run id *is* ``Run.id``, so the flow takes
no parameters and loads its own row. It validates the project's existing
workflow clone, runs snakemake as a subprocess under pixi, streams its
output into the Prefect run logger, and writes the terminal snapshot back
onto the row.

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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from prefect import flow, get_run_logger

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus, utcnow
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services.callback import (
    PendingCallback,
    pending_callback,
    send_pending,
)
from pypsa_app.backend.services.project_workdir import project_dir, snkmt_db_path
from pypsa_app.backend.services.run_status import (
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    TERMINAL_STATUSES,
    bump_heartbeat,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.run_flows import (
    _LOAD_ATTEMPTS,
    _LOAD_INTERVAL,
    RunNotFoundError,
    WorkflowFailedError,
    _flow_run_id,
)

# snkmt is a pure-stdlib query layer, so importing it costs nothing and needs
# none of the runs extra's dependencies.
from snakedispatch.snkmt import fetch_workflow_counts

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The app's own directory, excluded from the clone so nothing the app writes
# can ever read as a user change to the workflow tree.
_EXCLUDED = ".pypsa-app/"

# How long a terminated process group gets before it is killed outright.
TERMINATE_GRACE = 10.0


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


@dataclass(frozen=True)
class Workdir:
    """The prepared workflow clone a run executes in."""

    path: Path
    sha: str
    dirty: bool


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
    """Reuse the project's workflow checkout and report what it holds.

    A registered project's directory runs as-is: no clone, no checkout, HEAD
    recorded and nothing in the tree touched. A provisioned project's clone is
    made by the workspace task, never by a run: a missing clone here is a
    preparation failure, not something this flow fixes by cloning one itself.
    """
    clone_dir = spec.workdir

    if spec.in_place:
        if not (clone_dir / ".git").is_dir():
            msg = f"project directory is not a git repository: {clone_dir}"
            raise PreparationError(msg)
    elif not (clone_dir / ".git").is_dir():
        msg = (
            f"project workdir {clone_dir} has no workflow clone; "
            "create a workspace first"
        )
        raise PreparationError(msg)

    _exclude_app_files(clone_dir)
    sha = _git(clone_dir, "rev-parse", "HEAD").strip()
    dirty = _user_dirty(_git(clone_dir, "status", "--porcelain"))
    return Workdir(path=clone_dir, sha=sha, dirty=dirty)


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
        # A run executes the tree as the project pinned it. A registered
        # directory runs as-is, so its registration ref is never checked out.
        git_ref=None if in_place else project.workflow_ref,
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
        run.started_at = utcnow()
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
        bump_heartbeat(run_id)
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
    reason: str | None,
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

    ``reason`` is the client-facing ``REASON_*`` string for a status this flow
    itself forced (preparation failure, nonzero exit), or None for a clean
    exit or a cancellation. Never re-derived once a row has already settled.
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
            run.status_reason = reason
            run.completed_at = utcnow()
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
        # A row that sat QUEUED past the worker's own pickup must not read as
        # heartbeat-less to the reconcile poller before this flow ever reaches
        # _mark_running.
        bump_heartbeat(spec.run_id)
        db_path = spec.snkmt_db

        exit_code: int | None = None
        # Cancellation arrives as a BaseException Prefect raises inside the
        # flow; it never reaches an `except Exception`, so CANCELLED is the
        # default and the paths that know better overwrite it.
        status = RunStatus.CANCELLED
        # The client-facing reason for a status this flow itself forces. Stays
        # None for a clean exit or a cancellation.
        reason: str | None = None
        # True once _reset_snkmt_db has run: only from that point on does
        # db_path hold this run's own data rather than its predecessor's.
        counts_valid = False

        # Started here, before _prepare_workdir, so preparation is covered too
        # — not just execution. The row already got its first bump above;
        # this thread keeps it fresh for everything from here on.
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
                # poller's dead-worker check — before this flow got here.
                # Leave it exactly as it is: no snakemake launch, no callback.
                return
            _reset_snkmt_db(db_path)
            counts_valid = True
            exit_code = _execute(spec, workdir.path, db_path)
            if exit_code == 0:
                status = RunStatus.COMPLETED
                logger.info(
                    "Run flow completed",
                    extra={
                        "workflow": spec.workflow_url,
                        "configfile": spec.configfile,
                    },
                )
            else:
                status = RunStatus.FAILED
                reason = REASON_NONZERO_EXIT.format(code=exit_code)
        except PreparationError:
            status = RunStatus.FAILED
            reason = REASON_PREPARATION_FAILED
            raise
        except Exception:
            status = RunStatus.FAILED
            raise
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=5.0)
            _finalize(
                spec,
                status,
                exit_code,
                db_path,
                counts_valid=counts_valid,
                reason=reason,
            )

        if exit_code != 0:
            msg = f"snakemake exited with code {exit_code}"
            raise WorkflowFailedError(msg)


__all__ = ["run_workflow_local_flow"]
