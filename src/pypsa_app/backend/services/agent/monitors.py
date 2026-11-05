"""The monitor state machine (arm, evaluate, expire, claim).

An ``AgentMonitor`` watches one run or task id on behalf of a chat session. The tick
(``run_sync_interval``) is the only evaluator, calling ``evaluate_monitors`` once per
pass, deciding run-kind monitors from the ``runs`` table and task-kind monitors from
``tasks``. ``claim_deliveries`` then hands each session's settled monitors to
``services/agent/resume.py`` as one ``Delivery``, which carries the outcome into the
session as a turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from sqlalchemy import and_, func, or_, select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

from pypsa_app.backend.claims import claim
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import run_label
from pypsa_app.backend.liveness import current_instance_id, owner_gone
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    ProjectRole,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    Task,
    TaskStatus,
    utcnow,
)
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.services.agent.bundle import (
    bundle_verdict,
    settle_bundle_run,
)
from pypsa_app.backend.services.agent.handover import ANALYSE_LINE, complete_study
from pypsa_app.backend.services.agent.monitor_subjects import clear_monitor, json_safe
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.networks.store import run_networks
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.failures import failed_jobs_block, failure_line
from pypsa_app.backend.services.runs.record import failed_jobs_of
from pypsa_app.backend.services.tasks.queue import task_status, tasks_by_ids
from pypsa_app.backend.utils.refs import network_ref

if TYPE_CHECKING:
    from pypsa_app.backend.policy import Access

logger = logging.getLogger(__name__)

TASK_DEFAULT_TIMEOUT = timedelta(minutes=30)
MONITOR_MAX_TIMEOUT = timedelta(hours=2)
# Sorts a FAILED job with no `finished_at` first-never, as in `failed_jobs_of`.
_EPOCH = datetime(1970, 1, 1)  # noqa: DTZ001 naive, matching the TIMESTAMP columns

RUN_FIRE_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED}
)
# A completed run's note waits for its boards: the post-run tasks that
# classify its records and seed their Results and Compare boards, which the
# resume turn reads. A run completed longer ago than this fires regardless,
# so a stuck seeding never holds the note.
BOARDS_GRACE = timedelta(minutes=20)
_BOARD_TASK_KINDS = ("annotate", "seed_figures", "seed_comparisons")

_LOG_TAIL_LINES = 30
_LOG_TAIL_MAX_BYTES = 4000
_LOG_READ_WINDOW = _LOG_TAIL_MAX_BYTES * 8
_LOGS_UNAVAILABLE = "logs unavailable"
FAILURE_STATUSES = frozenset({RunStatus.FAILED, RunStatus.CRASHED})
_RESULT_JSON_CAP = 2000

# A task-kind monitor's decision, `armed` meaning no transition this pass.
_TaskDecision = tuple[Literal["fire", "clear", "armed"], dict[str, Any]]


class Delivery(NamedTuple):
    """One session's claimed settled monitors, ready to carry into a turn."""

    session_id: uuid.UUID
    monitor_ids: list[uuid.UUID]


def _resolve_deadline(kind: MonitorKind, timeout: timedelta | None) -> datetime | None:
    if timeout is not None:
        return utcnow() + min(timeout, MONITOR_MAX_TIMEOUT)
    if kind == MonitorKind.TASK:
        return utcnow() + TASK_DEFAULT_TIMEOUT
    return None


def arm_monitor(
    db: Session,
    *,
    session: AgentSession,
    kind: MonitorKind,
    subject_id: uuid.UUID,
    name: str,
    message: str,
    timeout: timedelta | None = None,
) -> AgentMonitor:
    """Arm a watch over ``subject_id`` for ``session``, idempotent while armed.

    Returns the existing row when one is already armed for this
    (session, subject_id) pair rather than arming a redundant second watch,
    so a tool the model calls twice on the same run or task never doubles up
    its delivery. ``timeout`` is capped at ``MONITOR_MAX_TIMEOUT``, and left
    unset a task gets ``TASK_DEFAULT_TIMEOUT`` while a run gets
    no deadline, since a run's own terminal states are the only signal it
    needs.
    """
    existing = db.scalar(
        select(AgentMonitor).where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.subject_id == subject_id,
            AgentMonitor.state == MonitorState.ARMED,
        )
    )
    if existing is not None:
        return existing
    monitor = AgentMonitor(
        session_id=session.id,
        subject_id=subject_id,
        kind=kind,
        name=name,
        message=message,
        deadline=_resolve_deadline(kind, timeout),
    )
    db.add(monitor)
    db.commit()
    db.refresh(monitor)
    return monitor


class MonitorSubjectNotFoundError(DomainError):
    """``arm_by_subject`` was handed an id that names neither a run in the
    turn's project nor a task the turn's own user queued."""

    status_code = 404


def arm_by_subject(
    db: Session,
    *,
    access: Access,
    session: AgentSession,
    subject_id: uuid.UUID,
    timeout: timedelta | None,
) -> AgentMonitor:
    """Arm a watch over ``subject_id`` for a run or task the session did not itself
    start.

    The kind is resolved from the id alone, a run in the turn's project or a task the
    turn's user queued, otherwise a 404.
    """
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    run = db.scalar(
        select(Run).where(Run.id == subject_id, Run.project_id == project.id)
    )
    if run is not None:
        name = run.configfile or run.workflow
        return arm_monitor(
            db,
            session=session,
            kind=MonitorKind.RUN,
            subject_id=subject_id,
            name=name,
            message=f"Watching run {subject_id} ({name}).",
            timeout=timeout,
        )
    owner_id = db.scalar(select(Task.user_id).where(Task.id == subject_id))
    if owner_id == user.id:
        return arm_monitor(
            db,
            session=session,
            kind=MonitorKind.TASK,
            subject_id=subject_id,
            name="task",
            message=f"Watching task {subject_id}.",
            timeout=timeout,
        )
    msg = f"No run or task {subject_id} to monitor"
    raise MonitorSubjectNotFoundError(msg)


def monitor_run_status(db: Session, monitor: AgentMonitor) -> RunStatus | None:
    """The watched run's current status, None for a task monitor or a run
    row that is gone."""
    if monitor.kind != MonitorKind.RUN:
        return None
    run = db.get(Run, monitor.subject_id)
    return run.status if run is not None else None


def to_response(monitor: AgentMonitor, run_status: RunStatus | None) -> MonitorResponse:
    """One monitor row as the client-facing shape, ``run_status`` supplied by
    the caller so every caller shares the one run join."""
    return MonitorResponse(
        id=monitor.id,
        kind=monitor.kind,
        subject_id=monitor.subject_id,
        name=monitor.name,
        state=monitor.state,
        started_at=monitor.created_at,
        settled_at=monitor.settled_at,
        run_status=run_status,
    )


# A monitor is "pending" once settled (fired or expired) but not yet carried
# into a resume turn; a cleared monitor is settled but never pending, and an
# armed one hasn't settled at all. ``active_monitors`` returns armed plus
# pending rows, the session response's whole monitors list.
_ARMED_OR_PENDING = or_(
    AgentMonitor.state == MonitorState.ARMED,
    and_(
        AgentMonitor.state.in_((MonitorState.FIRED, MonitorState.EXPIRED)),
        AgentMonitor.delivered_message_id.is_(None),
    ),
)


def active_monitors(
    db: Session, session_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[MonitorResponse]]:
    """Every armed or pending monitor for ``session_ids`` (see
    ``_ARMED_OR_PENDING``; a pending early-failure sibling is left out while
    its run's own armed row shows, and listed once that row is gone so the
    client keeps polling for its resume turn), one query left-joined to
    ``runs.status`` so a run-kind monitor's row carries its subject's current
    status, grouped by session and ordered by arming time. A cleared or
    delivered row never appears.
    """
    if not session_ids:
        return {}
    rows = db.execute(
        select(AgentMonitor, Run.status)
        .outerjoin(Run, Run.id == AgentMonitor.subject_id)
        .where(
            AgentMonitor.session_id.in_(session_ids),
            _ARMED_OR_PENDING,
        )
        .order_by(AgentMonitor.created_at)
    ).all()
    armed_subjects = {
        (m.session_id, m.subject_id, m.kind)
        for m, _ in rows
        if m.state == MonitorState.ARMED
    }
    by_session: dict[uuid.UUID, list[MonitorResponse]] = {}
    for monitor, run_status in rows:
        if (monitor.outcome or {}).get("early_failure") and (
            monitor.session_id,
            monitor.subject_id,
            monitor.kind,
        ) in armed_subjects:
            continue
        by_session.setdefault(monitor.session_id, []).append(
            to_response(monitor, run_status)
        )
    return by_session


def _fire(monitor: AgentMonitor, outcome: dict[str, Any], now: datetime) -> None:
    monitor.state = MonitorState.FIRED
    monitor.outcome = json_safe(outcome)
    monitor.settled_at = now


def _maybe_expire(
    monitor: AgentMonitor, current: dict[str, Any], now: datetime
) -> None:
    """Expire ``monitor`` once its deadline has passed, folding ``current`` into the
    outcome text.
    """
    if monitor.deadline is not None and monitor.deadline <= now:
        monitor.state = MonitorState.EXPIRED
        monitor.outcome = json_safe({"expired": True, **current})
        monitor.settled_at = now


def _decide_task_monitor(task: Task | None) -> _TaskDecision:
    """What a task-kind monitor's subject reports this pass, through the ``task_status``
    mapping the task-status route uses.

    A gone row (pruned, or deleted with its project) clears the monitor.
    """
    if task is None:
        return "clear", {"state": "missing"}
    status = task_status(task)
    if task.status is TaskStatus.SUCCEEDED:
        return "fire", {"state": "SUCCESS", "result": status.result}
    if task.status is TaskStatus.FAILED:
        return "fire", {"state": "FAILURE", "error": status.error}
    if task.status is TaskStatus.CANCELLED:
        return "clear", {"state": "REVOKED"}
    return "armed", {"state": status.state}


def _apply_run_decision(db: Session, monitor: AgentMonitor, now: datetime) -> None:
    run = db.get(Run, monitor.subject_id)
    if run is None:
        clear_monitor(monitor, {"status": "deleted"}, now)
        return
    if run.status is RunStatus.CANCELLED:
        clear_monitor(monitor, {"status": "CANCELLED"}, now)
        return
    if run.status in RUN_FIRE_STATUSES:
        if run.status is RunStatus.COMPLETED and _boards_pending(db, run, now):
            return
        _fire(
            monitor,
            {
                "status": run.status.value,
                "exit_code": run.exit_code,
                "status_reason": run.status_reason,
            },
            now,
        )
        return
    if monitor.early_fired_at is None:
        first_failed = db.scalar(
            select(RunJob.snakemake_job_id)
            .where(RunJob.run_id == run.id, RunJob.status == RunJobStatus.FAILED)
            .order_by(
                func.coalesce(RunJob.finished_at, _EPOCH), RunJob.snakemake_job_id
            )
            .limit(1)
        )
        if first_failed is not None:
            _fire_early_failure(db, monitor, run, first_failed, now)
    _maybe_expire(monitor, {"status": run.status.value}, now)


def _boards_pending(db: Session, run: Run, now: datetime) -> bool:
    """Whether the project's post-run tasks queued since `run` started (its
    records' classification and board seeds; see `_BOARD_TASK_KINDS`) are
    still queued or running, unless the run completed over `BOARDS_GRACE`
    ago. The tasks share one job group per project, so an older run's
    seeding still in the queue holds the note too: it runs first."""
    if run.completed_at is not None and now - run.completed_at > BOARDS_GRACE:
        return False
    since = run.started_at or run.created_at
    if since is None:
        return False
    pending = db.scalar(
        select(func.count())
        .select_from(Task)
        .where(
            Task.project_id == run.project_id,
            Task.kind.in_(_BOARD_TASK_KINDS),
            Task.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING)),
            Task.created_at >= since,
        )
    )
    return bool(pending)


def _fire_early_failure(
    db: Session, monitor: AgentMonitor, run: Run, snakemake_job_id: int, now: datetime
) -> None:
    """Deliver a live run's first failed job once, through a FIRED sibling row.

    The watch itself stays armed for the terminal status, so the sibling rides
    the ordinary claim/delivery/heal path unchanged. The stamp is a guarded
    UPDATE, so a second evaluator inserts no second sibling even on SQLite.
    """
    stamped = db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id == monitor.id, AgentMonitor.early_fired_at.is_(None))
        .values(early_fired_at=now)
        .execution_options(synchronize_session=False)
    )
    if cast("CursorResult[Any]", stamped).rowcount == 0:
        return
    monitor.early_fired_at = now
    db.add(
        AgentMonitor(
            session_id=monitor.session_id,
            subject_id=monitor.subject_id,
            kind=monitor.kind,
            name=monitor.name,
            message=monitor.message,
            state=MonitorState.FIRED,
            outcome={
                "early_failure": True,
                "status": run.status.value,
                "snakemake_job_id": snakemake_job_id,
            },
            settled_at=now,
        )
    )


def _apply_task_decision(
    monitor: AgentMonitor, decision: _TaskDecision, now: datetime
) -> None:
    action, payload = decision
    if action == "fire":
        _fire(monitor, payload, now)
    elif action == "clear":
        clear_monitor(monitor, payload, now)
    else:
        _maybe_expire(monitor, payload, now)


def _evaluate_armed() -> None:
    """Write every armed monitor's transition, off the event loop.

    Rows another writer settled or another replica holds are skipped, and one monitor
    raising is logged and isolated from the batch.
    """
    now = utcnow()
    with new_session() as db:
        monitors = db.scalars(
            claim(select(AgentMonitor).where(AgentMonitor.state == MonitorState.ARMED))
        ).all()
        tasks = tasks_by_ids(
            db, [m.subject_id for m in monitors if m.kind == MonitorKind.TASK]
        )
        for monitor in monitors:
            try:
                if monitor.kind == MonitorKind.RUN:
                    _apply_run_decision(db, monitor, now)
                    continue
                _apply_task_decision(
                    monitor,
                    _decide_task_monitor(tasks.get(monitor.subject_id)),
                    now,
                )
            except Exception:
                logger.warning(
                    "Monitor evaluation failed",
                    extra={"monitor_id": str(monitor.id)},
                    exc_info=True,
                )
        db.commit()


async def evaluate_monitors() -> None:
    """One evaluation pass over every armed monitor, in a worker thread."""
    await asyncio.to_thread(_evaluate_armed)


def _claim_delivered(
    db: Session,
    monitor_id: uuid.UUID,
    now: datetime,
    *,
    delivered_message_id: uuid.UUID | None = None,
) -> bool:
    """Atomically stamp one monitor's ``delivered_at`` (and, when the caller
    has one in hand, ``delivered_message_id``), true only if this call won
    the race.

    A conditional ``UPDATE ... WHERE delivered_at IS NULL``, not a
    select-then-write, since ``claim_deliveries`` (the reconcile tick) and
    ``monitor_context`` (a turn opening) can both reach the same settled row
    at once, and only whichever's UPDATE lands first may actually claim it.
    The other sees ``rowcount == 0`` and leaves the row alone, so a monitor
    is never delivered twice. ``claim_deliveries`` stamps only ``delivered_at``
    here (its own ``delivered_message_id`` follows once ``resume.py`` knows
    which event row carried the note); ``monitor_context`` already has that
    id -- the turn's own freshly flushed prompt row -- and stamps both in the
    same write, so an inline-claimed row leaves the pending list for good
    instead of waiting on a resume turn that will never come.
    """
    values: dict[str, Any] = {
        "delivered_at": now,
        "claimed_by_instance_id": current_instance_id(),
    }
    if delivered_message_id is not None:
        values["delivered_message_id"] = delivered_message_id
    result = db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id == monitor_id, AgentMonitor.delivered_at.is_(None))
        .values(**values)
    )
    return cast("CursorResult[Any]", result).rowcount > 0


def stamp_delivered(
    db: Session, monitor_ids: list[uuid.UUID], message_id: uuid.UUID
) -> bool:
    """Stamp ``delivered_message_id`` on ``monitor_ids``, true only if every
    one was stamped.

    Guarded on this instance still holding the claim: a reaper that gave the
    monitors to someone else in the meantime matches fewer rows. Caller
    commits, or rolls back on False.
    """
    result = db.execute(
        update(AgentMonitor)
        .where(
            AgentMonitor.id.in_(monitor_ids),
            AgentMonitor.claimed_by_instance_id == current_instance_id(),
            AgentMonitor.delivered_message_id.is_(None),
        )
        .values(delivered_message_id=message_id)
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount == len(monitor_ids)


def reset_delivered(db: Session, monitor_ids: list[uuid.UUID]) -> None:
    """Reset ``delivered_at`` and ``delivered_message_id`` back to NULL for
    exactly ``monitor_ids``, the failure-path mirror of ``_claim_delivered``
    (and of ``stamp_delivered``).

    Narrowed to this delivery's own ids, same as the claim it undoes, so a
    monitor another delivery has since claimed in the meantime is left
    alone. Caller commits.
    """
    db.execute(
        update(AgentMonitor)
        .where(
            AgentMonitor.id.in_(monitor_ids),
            AgentMonitor.claimed_by_instance_id == current_instance_id(),
        )
        .values(
            delivered_at=None,
            delivered_message_id=None,
            claimed_by_instance_id=None,
        )
    )


def unclaim_delivery(monitor_ids: list[uuid.UUID]) -> None:
    """Un-claim ``monitor_ids`` from a fresh session, run in a thread, for
    ``start_resume_turn`` when its delivery failed before committing."""
    with new_session() as db:
        reset_delivered(db, monitor_ids)
        db.commit()


def reap_stale_claims(db: Session) -> int:
    """Release monitors claimed but never delivered by an instance now gone.

    A crash between ``claim_deliveries`` and ``_prepare_delivery``'s commit
    leaves ``delivered_at`` set without ``delivered_message_id``, and nothing
    claims it again. Caller commits. Returns the count released.
    """
    result = db.execute(
        update(AgentMonitor)
        .where(
            AgentMonitor.delivered_at.is_not(None),
            AgentMonitor.delivered_message_id.is_(None),
            owner_gone(AgentMonitor.claimed_by_instance_id),
        )
        .values(delivered_at=None, claimed_by_instance_id=None)
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount


def _has_streaming_message(db: Session, session_id: uuid.UUID) -> bool:
    """A cheap pre-filter: whether ``session_id`` has any open row.

    The partial unique index on ``agent_messages`` is the real guard against a
    colliding resume turn.
    """
    return (
        db.scalar(
            select(AgentMessage.id)
            .where(
                AgentMessage.session_id == session_id,
                AgentMessage.status.in_(OPEN_STATUSES),
            )
            .limit(1)
        )
        is not None
    )


def claim_deliveries() -> list[Delivery]:
    """Claim every session's settled, undelivered monitors as one delivery.

    Selects fired or expired rows with ``delivered_at`` still null, skips a
    session that looks already live (deleted, or a streaming message present
    per ``_has_streaming_message``'s cheap pre-filter), and atomically stamps
    ``delivered_at`` on the rest before returning. Cleared rows are never
    claimed here, they ride the next turn's opening context instead,
    whenever the model starts one on its own.
    """
    with new_session() as db:
        settled = db.scalars(
            select(AgentMonitor)
            .where(
                AgentMonitor.state.in_((MonitorState.FIRED, MonitorState.EXPIRED)),
                AgentMonitor.delivered_at.is_(None),
            )
            .order_by(AgentMonitor.created_at)
        ).all()
        if not settled:
            return []

        by_session: dict[uuid.UUID, list[AgentMonitor]] = {}
        for monitor in settled:
            by_session.setdefault(monitor.session_id, []).append(monitor)

        now = utcnow()
        deliveries: list[Delivery] = []
        for session_id, monitors in by_session.items():
            session = db.get(AgentSession, session_id)
            if session is None or _has_streaming_message(db, session_id):
                continue
            claimed_ids = [
                monitor.id
                for monitor in monitors
                if _claim_delivered(db, monitor.id, now)
            ]
            if claimed_ids:
                deliveries.append(
                    Delivery(session_id=session_id, monitor_ids=claimed_ids)
                )
        db.commit()
        return deliveries


def _truncate_tail(text: str) -> str:
    """The last lines of ``text``, bounded to a byte budget past that."""
    tail = "\n".join(text.splitlines()[-_LOG_TAIL_LINES:])
    if len(tail) > _LOG_TAIL_MAX_BYTES:
        tail = tail[-_LOG_TAIL_MAX_BYTES:]
    return tail


def log_tail(run: Run) -> str:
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
    """The status line, imported networks, an optional bundle verdict with its
    handover line, and for a failed run its failed jobs, closing on a pointer
    to the diagnose tool.

    A bundle run settles, and may hand the study over (close it), before the
    run's networks are read off its records (``run_networks``), which finalize
    already converted. The console tail only shows when no failed job carries
    an exception.
    """
    bundle_lines: list[str] = []
    diagnose = True
    if run.kind == "bundle":
        settled = settle_bundle_run(db, run)
        bundle_lines = ["", settled.text]
        # Transient and infra-error verdicts are not the diagnostician's job.
        diagnose = bundle_verdict(settled.text) not in ("transient", "infra-error")
        handover = complete_study(db, run, settled)
        if handover is not None:
            bundle_lines.append(handover)
            if run.agent_session is not None and run.agent_session.study_closed_at:
                # The study closed on this run: the resume turn is Bob's, and
                # this line tells him what the handover asks of him.
                bundle_lines.append(ANALYSE_LINE.format(run_id=run.id))
    networks = run_networks(run.project, run.id)
    listed = (
        ", ".join(f"{network_ref(n.path)} ({n.name})" for n in networks)
        if networks
        else "none"
    )
    status_line = f"Run {run.id} finished with status {run.status.value}"
    if run.exit_code is not None:
        status_line += f" (exit code {run.exit_code})"
    lines = [f"{status_line}.", f"Networks from this run: {listed}", *bundle_lines]
    if run.status in FAILURE_STATUSES:
        failed = failed_jobs_of(run)
        block = failed_jobs_block(run.project, failed)
        if block is not None:
            lines += ["", block]
        if not any(failure_line(job) for job in failed):
            lines += ["", "Recent logs:", log_tail(run)]
        lines.append("")
        if diagnose:
            lines.append(
                f"Call diagnose_run({run.id}) to find the cause and prepare a fix."
            )
        lines += [
            f"Call get_run_status({run.id}) for each failed job's details.",
        ]
    return "\n".join(lines)


def _run_early_failure_text(
    run: Run,
    *,
    recorded_status: str,
    cancellable: bool,
) -> str:
    """Wake text for a live run's first failed job.

    Rendered at delivery, so a run that has since ended shrinks to a head line.
    """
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
        log_tail(run),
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
    if outcome.get("early_failure"):
        return _run_early_failure_text(
            run,
            recorded_status=str(outcome.get("status", run.status.value)),
            cancellable=run.agent_session_id == monitor.session_id,
        )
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
    if outcome.get("state") == "FAILURE":
        return (
            f"Task {monitor.name} ({monitor.subject_id}) failed: {outcome.get('error')}"
        )
    return _task_success_text(monitor, outcome.get("result"))


def outcome_text(db: Session, monitor: AgentMonitor) -> str:
    """One model-facing paragraph reporting a settled monitor's outcome."""
    if monitor.kind == MonitorKind.RUN:
        return _run_outcome_text(db, monitor)
    return _task_outcome_text(monitor)


def monitor_context(
    db: Session,
    session: AgentSession,
    *,
    delivered_message_id: uuid.UUID | None,
) -> dict[str, Any]:
    """The turn-opening ``MonitorContext`` shape for ``session``, every still
    armed row plus one note per row that settled since the last turn and no
    event message has yet carried.

    Each settled, undelivered row is atomically claimed through
    ``_claim_delivered`` first (the same guard ``claim_deliveries`` uses), so
    a row the reconcile tick claims in the same window is skipped here
    rather than turned into a duplicate note. ``delivered_message_id``, when
    given, is stamped on every row this call claims -- ``open_spec`` passes
    its freshly flushed prompt row's id, so an inline claim settles the row
    for good instead of leaving ``delivered_message_id`` null forever (only
    ``claim_deliveries``'s tick-phase claim, which has no message id yet,
    ever leaves it unset). A cleared row's note reuses ``outcome_text``'s
    CLEARED wording, which already names what happened (cancelled, deleted,
    revoked) instead of one generic phrase. Does not commit -- the caller's
    own commit (opening the turn this context feeds) covers these claims too.
    """
    armed_rows = db.scalars(
        select(AgentMonitor)
        .where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.state == MonitorState.ARMED,
        )
        .order_by(AgentMonitor.created_at)
    ).all()
    armed = [
        {
            "id": str(monitor.id),
            "kind": str(monitor.kind),
            "subject_id": str(monitor.subject_id),
            "name": monitor.name,
            "started_at": monitor.created_at.isoformat(),
            "deadline": (
                monitor.deadline.isoformat() if monitor.deadline is not None else None
            ),
        }
        for monitor in armed_rows
    ]

    undelivered = db.scalars(
        select(AgentMonitor)
        .where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.state != MonitorState.ARMED,
            AgentMonitor.delivered_at.is_(None),
        )
        .order_by(AgentMonitor.created_at)
    ).all()
    now = utcnow()
    notes = [
        outcome_text(db, monitor)
        for monitor in undelivered
        if _claim_delivered(
            db, monitor.id, now, delivered_message_id=delivered_message_id
        )
    ]

    return {"armed": armed, "notes": notes}


__all__ = [
    "MONITOR_MAX_TIMEOUT",
    "RUN_FIRE_STATUSES",
    "TASK_DEFAULT_TIMEOUT",
    "Delivery",
    "MonitorSubjectNotFoundError",
    "active_monitors",
    "arm_by_subject",
    "arm_monitor",
    "claim_deliveries",
    "evaluate_monitors",
    "monitor_context",
    "outcome_text",
    "reset_delivered",
    "to_response",
    "unclaim_delivery",
]
