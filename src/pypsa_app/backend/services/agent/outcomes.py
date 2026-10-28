"""Model-facing prose for a settled monitor, read from the database only.

``outcome_text`` renders one monitor's outcome for the assistant: a run's status,
networks, bundle verdict and failed jobs, or a task's result. ``early_wake_text``
renders a live run's first failed job. Nothing here writes.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import (
    AgentMonitor,
    BundleRunVerdict,
    MonitorKind,
    MonitorState,
    Run,
    RunStatus,
    TaskStatus,
)
from pypsa_app.backend.referee.verdict import Finding, Verdict
from pypsa_app.backend.services.networks.store import run_networks
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.failures import failed_jobs_block, failure_line
from pypsa_app.backend.services.runs.live import run_label
from pypsa_app.backend.services.runs.record import failed_jobs_of
from pypsa_app.backend.utils.refs import network_ref
from pypsa_app.backend.workdir.paths import (
    MANIFEST_NAME,
    bundle_run_key,
    bundle_run_relfile,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_LOG_TAIL_LINES = 30
_LOG_TAIL_MAX_BYTES = 4000
_LOG_READ_WINDOW = _LOG_TAIL_MAX_BYTES * 8
_LOGS_UNAVAILABLE = "logs unavailable"
_FAILURE_STATUSES = frozenset({RunStatus.FAILED, RunStatus.CRASHED})
_RESULT_JSON_CAP = 2000


def verdict_block(row: BundleRunVerdict | None, manifest_relpath: str | None) -> str:
    """The bundle verdict block rendered from its settled row.

    A missing row renders as an infra-error, since settlement never recorded one.
    """
    verdict: str = "infra-error"
    cause: str | None = "no settlement recorded"
    findings: list[dict[str, Any]] = []
    if row is not None:
        verdict, cause, findings = row.verdict, row.cause, row.findings or []
    lines = [f"Bundle verdict: {verdict}"]
    if cause:
        lines.append(f"Cause: {cause}")
    elif verdict != "pass":
        verdict_obj = Verdict(
            checker="bundle-settlement", findings=[Finding(**f) for f in findings]
        )
        if verdict_obj.findings:
            lines.append(verdict_obj.fail_lines())
    if manifest_relpath is not None:
        lines.append(f"Manifest: {manifest_relpath} (session artifact)")
    return "\n".join(lines)


def task_failure(outcome: dict[str, Any]) -> tuple[bool, str | None]:
    """Whether a fired task-kind outcome counts as failed, and its error."""
    if outcome.get("state") == TaskStatus.FAILED.value:
        return True, outcome.get("error")
    return False, None


def _truncate_tail(text: str) -> str:
    """The last lines of ``text``, bounded to a byte budget past that."""
    tail = "\n".join(text.splitlines()[-_LOG_TAIL_LINES:])
    if len(tail) > _LOG_TAIL_MAX_BYTES:
        tail = tail[-_LOG_TAIL_MAX_BYTES:]
    return tail


def _log_tail(run: Run) -> str:
    """The last log lines of a failed run's app-side console log.

    Degrades to a note when the file never got written (a run that crashed
    before it ever launched) or a read fails outright.
    """
    try:
        text = storage.read_console_tail(run.id, _LOG_READ_WINDOW)
    except OSError:
        logger.warning("Log tail read failed for run %s", run.id, exc_info=True)
        return _LOGS_UNAVAILABLE
    return _truncate_tail(text) or _LOGS_UNAVAILABLE


def _run_fired_text(db: Session, run: Run) -> str:
    """The status line, imported networks, an optional bundle verdict, and
    for a failed run its failed jobs, closing on a pointer to the status tool.

    The console tail only shows when no failed job carries an exception.
    """
    networks = run_networks(run.project, run.id)
    listed = (
        ", ".join(f"{network_ref(n.path)} ({n.name})" for n in networks)
        if networks
        else "none"
    )
    status_line = f"Run {run.id} finished with status {run.status.value}"
    if run.exit_code is not None:
        status_line += f" (exit code {run.exit_code})"
    lines = [f"{status_line}.", f"Networks from this run: {listed}"]
    diagnose = True
    if run.kind == "bundle":
        row = db.get(BundleRunVerdict, run.id)
        index = bundle_run_key(run.configfile or "")
        manifest = (
            bundle_run_relfile(index, MANIFEST_NAME) if index is not None else None
        )
        lines = [verdict_block(row, manifest), "", *lines]
        # Transient and infra-error verdicts are not the diagnostician's job.
        diagnose = row is None or row.verdict not in ("transient", "infra-error")
    if run.status in _FAILURE_STATUSES:
        failed = failed_jobs_of(run)
        block = failed_jobs_block(run.project, failed)
        if block is not None:
            lines += ["", block]
        if not any(failure_line(job) for job in failed):
            lines += ["", "Recent logs:", _log_tail(run)]
        lines.append("")
        if diagnose:
            lines.append(
                'Call delegate(agent="diagnostician", '
                f'brief="Diagnose failed run {run.id}.") '
                "to find the cause and prepare a fix."
            )
        lines += [
            f"Call get_run_status({run.id}) for each failed job's details.",
        ]
    return "\n".join(lines)


def early_wake_text(db: Session, monitor: AgentMonitor) -> str:
    """Wake text for a live run's first failed job.

    Rendered at delivery, so a run that has since ended shrinks to a head line.
    The recorded status comes from the monitor's outcome, else the run's own.
    """
    run = db.get(Run, monitor.subject_id)
    if run is None:
        return f"Run {monitor.name} ({monitor.subject_id}) is no longer available."
    recorded_status = str((monitor.outcome or {}).get("status", run.status.value))
    cancellable = run.agent_session_id == monitor.session_id
    ended = run.status not in (RunStatus.QUEUED, RunStatus.RUNNING)
    label = f"Run {run.id} ({run_label(run)})"
    if ended:
        outcome = (
            "it was since cancelled"
            if run.status is RunStatus.CANCELLED
            else f"it has since ended with status {run.status.value}"
        )
        return f"{label}: a job failed while the run was {recorded_status}; {outcome}."
    lines = [f"{label}: a job failed, the run is still {recorded_status}."]
    block = failed_jobs_block(run.project, failed_jobs_of(run))
    if block is not None:
        lines += ["", block]
    lines += [
        "",
        f"{run.jobs_finished or 0} of {run.total_job_count or 0} jobs finished.",
        "",
        "Recent logs:",
        _log_tail(run),
        "",
    ]
    if cancellable:
        lines.append(
            "It keeps going under keep-going. "
            f"Call cancel_run({run.id}) to stop it, or tell the user and wait."
        )
    else:
        lines.append(
            "This session did not start it, so the assistant cannot cancel it; "
            "the user can cancel it from the run page."
        )
    lines.append("You will be woken again when it ends.")
    return "\n".join(lines)


def _run_outcome_text(db: Session, monitor: AgentMonitor) -> str:
    outcome = monitor.outcome or {}
    if monitor.state == MonitorState.EXPIRED:
        status = outcome.get("status", "unknown")
        return (
            f"Monitor {monitor.id} on run {monitor.name} ({monitor.subject_id}) "
            f"timed out; the run is still {status}. "
            f"Call monitor({monitor.subject_id}) to keep waiting."
        )
    if monitor.state == MonitorState.CLEARED:
        status = outcome.get("status", "unknown")
        return (
            f"Monitor {monitor.id} on run {monitor.name} ({monitor.subject_id}) "
            f"cleared: {status}."
        )
    run = db.get(Run, monitor.subject_id)
    if run is None:
        return f"Run {monitor.name} ({monitor.subject_id}) is no longer available."
    return _run_fired_text(db, run)


def _task_success_text(monitor: AgentMonitor, result: Any) -> str:
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, str):
        return f"Task {monitor.name} ({monitor.subject_id}) finished at commit {data}."
    header = f"Task {monitor.name} ({monitor.subject_id}) finished."
    rendered = json.dumps(data, default=str)[:_RESULT_JSON_CAP]
    return f"{header}\n{rendered}"


def _task_outcome_text(monitor: AgentMonitor) -> str:
    outcome = monitor.outcome or {}
    if monitor.state == MonitorState.EXPIRED:
        state = outcome.get("state", "unknown")
        return (
            f"Monitor {monitor.id} on task {monitor.name} ({monitor.subject_id}) "
            f"timed out; the task is still {state}. "
            f"Call monitor({monitor.subject_id}) to keep waiting."
        )
    if monitor.state == MonitorState.CLEARED:
        state = outcome.get("state", "unknown")
        return (
            f"Monitor {monitor.id} on task {monitor.name} ({monitor.subject_id}) "
            f"cleared: {state}."
        )
    if task_failure(outcome)[0]:
        return (
            f"Task {monitor.name} ({monitor.subject_id}) failed: {outcome.get('error')}"
        )
    return _task_success_text(monitor, outcome.get("result"))


def outcome_text(db: Session, monitor: AgentMonitor) -> str:
    """One model-facing paragraph reporting a settled monitor's outcome."""
    if monitor.kind == MonitorKind.RUN:
        return _run_outcome_text(db, monitor)
    return _task_outcome_text(monitor)
