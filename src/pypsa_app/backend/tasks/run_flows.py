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
from pypsa_app.backend.services.project_workdir import snkmt_db_path
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES, apply_job_snapshot
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.services.workdir_git import CONTROL_FILES, workflow_dir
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
    """True when porcelain output shows changes the app did not create."""
    return any(
        line[3:].strip().strip('"').rstrip("/") not in CONTROL_FILES
        for line in status.splitlines()
    )


def _scrub_control_files(clone_dir: Path) -> None:
    """Drop control files an earlier execution left inside the clone.

    Includes a stale ``snkmt.db``: this flow logs into the app-private one, and
    a leftover in the tree would only ever read as a dirty workdir.
    """
    for name in CONTROL_FILES:
        (clone_dir / name).unlink(missing_ok=True)


def _exclude_app_files(clone_dir: Path) -> None:
    """Keep the app's own directory out of the clone's git status."""
    exclude = clone_dir / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    if _EXCLUDED not in lines:
        lines.append(_EXCLUDED)
        exclude.write_text("\n".join(lines) + "\n")


def _prepare_workdir(
    project_id: uuid.UUID, workflow_url: str, git_ref: str | None
) -> Workdir:
    """Clone or reuse the project's workflow clone and report what it holds.

    A clone is bound to the URL it came from: a project whose workflow moved is
    a preparation failure, not a silent re-clone over someone's work tree.
    Checking out a ref refuses to run over local modifications.
    """
    clone_dir = workflow_dir(project_id)
    clone_dir.parent.mkdir(parents=True, exist_ok=True)

    if not clone_dir.is_dir():
        logger.info("Cloning %s into %s", workflow_url, clone_dir)
        _git(clone_dir.parent, "clone", workflow_url, str(clone_dir))
    else:
        _scrub_control_files(clone_dir)
        origin = _git(clone_dir, "remote", "get-url", "origin").strip()
        if origin != workflow_url:
            msg = (
                f"project workdir is bound to origin {origin}, "
                f"cannot run {workflow_url}"
            )
            raise PreparationError(msg)

    _exclude_app_files(clone_dir)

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
    return RunSpec(
        run_id=run.id,
        project_id=project.id,
        workflow_url=run.workflow,
        # A run executes the tree as the project pinned it; the row's own ref
        # only ever repeats that pin.
        git_ref=run.git_ref or project.workflow_ref,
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


def _mark_running(spec: RunSpec, workdir: Workdir) -> None:
    """Publish that execution started, along with what tree it started on."""
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return
        run.status = RunStatus.RUNNING
        run.started_at = _now()
        run.git_ref = spec.git_ref
        run.git_sha = workdir.sha
        run.git_dirty = workdir.dirty
        db.commit()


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
    """
    counts = _read_counts(db_path) if counts_valid else None
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return
        run.status = status
        run.exit_code = exit_code
        run.completed_at = _now()
        if counts is not None:
            run.total_job_count, run.jobs_finished = counts
        project = db.get(Project, spec.project_id)
        if project is not None and project.workflow_sha is None and run.git_sha:
            project.workflow_sha = run.git_sha
        db.commit()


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
    db_path = snkmt_db_path(spec.project_id)

    exit_code: int | None = None
    # Cancellation arrives as a BaseException Prefect raises inside the flow;
    # it never reaches an `except Exception`, so CANCELLED is the default and
    # the paths that know better overwrite it.
    status = RunStatus.CANCELLED
    # True once _reset_snkmt_db has run: only from that point on does
    # db_path hold this run's own data rather than its predecessor's.
    counts_valid = False
    try:
        workdir = _prepare_workdir(spec.project_id, spec.workflow_url, spec.git_ref)
        _write_extra_files(workdir.path, spec.extra_files)
        _mark_running(spec, workdir)
        _reset_snkmt_db(db_path)
        counts_valid = True
        exit_code = _execute(spec, workdir.path, db_path)
        status = RunStatus.COMPLETED if exit_code == 0 else RunStatus.FAILED
    except Exception:
        status = RunStatus.FAILED
        raise
    finally:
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


@dataclass(frozen=True)
class HpcRunSpec:
    """Everything the wrapper flow needs off the run row to submit and poll it."""

    run_id: uuid.UUID
    backend_id: uuid.UUID
    project_id: uuid.UUID
    workflow: str
    configfile: str | None
    # None (rather than an empty container), same as the Run columns
    # themselves: _submit_payload drops absent keys exactly as
    # _create_hpc_run's request-body-driven payload does, and coercing an
    # unset field to `[]`/`{}` here would defeat that.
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
    """The submit payload, built from the row exactly as ``_create_hpc_run`` does.

    ``env_vars`` is part of that route's payload too, but has no column on
    ``Run`` to read it back from, so a run submitted through this flow never
    carries any.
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
    """Record the freshly submitted job id and its first snapshot."""
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before it could record its job id"
            raise RunNotFoundError(msg)
        run.snakedispatch_job_id = job_id
        apply_job_snapshot(run, result)
        db.commit()
        return run.status


def _poll_job(
    spec: HpcRunSpec, client: SnakedispatchClient, job_id: uuid.UUID
) -> RunStatus:
    """One poll: fetch the job, apply its snapshot, and report the row's status."""
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished mid-poll"
            raise RunNotFoundError(msg)
        job = client.get_job(str(job_id))
        apply_job_snapshot(run, job)
        db.commit()
        return run.status


def _cancel_job_and_mark_row(
    spec: HpcRunSpec, client: SnakedispatchClient, job_id: uuid.UUID
) -> None:
    """Best-effort remote cancel, then force the row terminal.

    Called from a ``finally`` that also covers the ``TerminationSignal``
    Prefect raises inside the flow on cancellation, so a Snakedispatch error
    here must never mask that signal by raising over it.
    """
    with contextlib.suppress(SnakedispatchError):
        client.cancel_job(str(job_id))
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None and run.status not in TERMINAL_STATUSES:
            run.status = RunStatus.CANCELLED
            run.completed_at = _now()
            db.commit()


@flow(name="run-workflow-snakedispatch")
def run_workflow_snakedispatch_flow() -> None:
    """Submit the run whose id is this flow run's id, then poll it to completion.

    Raises when the remote job ends FAILED or ERROR, so the flow run's state
    and the row's status tell the same story. Cancellation arrives as a
    BaseException Prefect raises inside the flow; the ``finally`` covers it by
    cancelling the remote job and forcing the row CANCELLED whenever it fires
    before the job reached a terminal status on its own.
    """
    spec = _load_hpc_spec(_flow_run_id())
    client = _resolve_client(spec.backend_id)

    result = client.submit_job(_submit_payload(spec))
    job_id = uuid.UUID(result["job_id"])
    status = _mark_submitted(spec, job_id, result)
    terminal = status in TERMINAL_STATUSES

    try:
        while not terminal:
            time.sleep(_HPC_POLL_INTERVAL)
            status = _poll_job(spec, client, job_id)
            terminal = status in TERMINAL_STATUSES
    finally:
        if not terminal:
            _cancel_job_and_mark_row(spec, client, job_id)

    if status in (RunStatus.FAILED, RunStatus.CRASHED):
        msg = f"Snakedispatch job {job_id} ended with status {status}"
        raise WorkflowFailedError(msg)


__all__ = ["run_workflow_local_flow", "run_workflow_snakedispatch_flow"]
