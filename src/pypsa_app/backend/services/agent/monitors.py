"""The monitor state machine (arm, evaluate, fire, expire, clear, early wake).

An ``AgentMonitor`` watches one run or task id on behalf of a chat session. The tick's
evaluate phase is the only evaluator, calling ``evaluate_monitors`` once per
pass, deciding run-kind monitors from the ``runs`` table (a study run also waits for
its settled verdict) and task-kind monitors from ``tasks``. The same pass enqueues one
``delivery`` job per session with a pending wake, which ``services/agent/resume.py``
carries into the session as a turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from sqlalchemy import and_, distinct, exists, or_, select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import (
    SweepLock,
    for_update_skip_locked,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    Job,
    MonitorKind,
    MonitorState,
    ProjectRole,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    StudyRun,
    Task,
    TaskStatus,
    utcnow,
)
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.tasks.queue import task_status, tasks_by_ids

if TYPE_CHECKING:
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

TASK_DEFAULT_TIMEOUT = timedelta(minutes=30)
MONITOR_MAX_TIMEOUT = timedelta(hours=2)

RUN_FIRE_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED}
)

# A task-kind monitor's decision, `armed` meaning no transition this pass.
_TaskDecision = tuple[Literal["fire", "clear", "armed"], dict[str, Any]]


class PendingWakes(NamedTuple):
    """A session's undelivered wakes: settled rows and armed rows with an early wake."""

    settled: list[AgentMonitor]
    early: list[AgentMonitor]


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
    raise NotFoundError(msg)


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


# Pending means fired or expired and not yet carried into an event message.
_SETTLED_PENDING = and_(
    AgentMonitor.state.in_((MonitorState.FIRED, MonitorState.EXPIRED)),
    AgentMonitor.delivered_message_id.is_(None),
)
# An armed monitor whose run's first failed job woke nobody yet.
_EARLY_PENDING = and_(
    AgentMonitor.state == MonitorState.ARMED,
    AgentMonitor.early_fired_at.is_not(None),
    AgentMonitor.early_delivered_message_id.is_(None),
)


def active_monitors(
    db: Session, session_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[MonitorResponse]]:
    """Every armed or pending monitor for ``session_ids``, one query left-joined to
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
            or_(AgentMonitor.state == MonitorState.ARMED, _SETTLED_PENDING),
        )
        .order_by(AgentMonitor.created_at)
    ).all()
    by_session: dict[uuid.UUID, list[MonitorResponse]] = {}
    for monitor, run_status in rows:
        by_session.setdefault(monitor.session_id, []).append(
            to_response(monitor, run_status)
        )
    return by_session


def pending_wakes(db: Session, session_id: uuid.UUID) -> PendingWakes:
    """``session_id``'s settled undelivered rows and its armed rows with an
    undelivered early wake, each ordered by arming time."""
    settled = db.scalars(
        select(AgentMonitor)
        .where(AgentMonitor.session_id == session_id, _SETTLED_PENDING)
        .order_by(AgentMonitor.created_at)
    ).all()
    early = db.scalars(
        select(AgentMonitor)
        .where(AgentMonitor.session_id == session_id, _EARLY_PENDING)
        .order_by(AgentMonitor.created_at)
    ).all()
    return PendingWakes(list(settled), list(early))


def json_safe(outcome: dict[str, Any]) -> dict[str, Any]:
    """Coerce ``outcome`` to plain JSON before the JSON column, so a stray non-JSON
    value cannot crash the commit of a whole ``evaluate_monitors`` batch.
    """
    return cast("dict[str, Any]", json.loads(json.dumps(outcome, default=str)))


def clear_monitor(
    monitor: AgentMonitor, outcome: dict[str, Any], now: datetime
) -> None:
    monitor.state = MonitorState.CLEARED
    monitor.outcome = json_safe(outcome)
    monitor.settled_at = now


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
        return "fire", {"state": task.status.value, "result": status.result}
    if task.status is TaskStatus.FAILED:
        return "fire", {"state": task.status.value, "error": status.error}
    if task.status is TaskStatus.CANCELLED:
        return "clear", {"state": task.status.value}
    return "armed", {"state": task.status.value}


def _stamp_early(db: Session, monitor: AgentMonitor, now: datetime) -> None:
    """Stamp the one early wake of a live run's first failed job.

    The guarded UPDATE keeps a second evaluator from stamping twice, even on SQLite.
    """
    stamped = db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id == monitor.id, AgentMonitor.early_fired_at.is_(None))
        .values(early_fired_at=now)
        .execution_options(synchronize_session=False)
    )
    if cast("CursorResult[Any]", stamped).rowcount:
        monitor.early_fired_at = now


def _apply_run_decision(db: Session, monitor: AgentMonitor, now: datetime) -> None:
    run = db.get(Run, monitor.subject_id)
    if run is None:
        clear_monitor(monitor, {"status": "deleted"}, now)
        return
    if run.status is RunStatus.CANCELLED:
        clear_monitor(monitor, {"status": "CANCELLED"}, now)
        return
    if run.status in RUN_FIRE_STATUSES:
        # A study run's verdict is written by its settle job, so wait for it.
        study_run = None if run.study_id is None else db.get(StudyRun, run.id)
        if run.study_id is None or (
            study_run is not None and study_run.verdict is not None
        ):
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
        # Only the verdict row is missing, and the settle job's attempts cap
        # writes a give-up row, so stay armed rather than expire.
        return
    if monitor.early_fired_at is None:
        failed = db.scalar(
            select(
                exists().where(
                    RunJob.run_id == run.id, RunJob.status == RunJobStatus.FAILED
                )
            )
        )
        if failed:
            _stamp_early(db, monitor, now)
    _maybe_expire(monitor, {"status": run.status.value}, now)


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


def _enqueue_deliveries(db: Session) -> None:
    """Enqueue one ``delivery`` job per session with a pending wake and none open.

    State-based, so a wake settled while a delivery was already running reaches the
    session on the next tick. The caller commits.
    """
    open_delivery = exists().where(
        Job.kind == "delivery",
        Job.ref_id == AgentMonitor.session_id,
        Job.done_at.is_(None),
    )
    session_ids = db.scalars(
        select(distinct(AgentMonitor.session_id)).where(
            or_(_SETTLED_PENDING, _EARLY_PENDING), ~open_delivery
        )
    ).all()
    for session_id in session_ids:
        jobs.enqueue(db, "delivery", session_id, group_key=f"session:{session_id}")


def _evaluate_armed() -> None:
    """Write every armed monitor's transition and enqueue the deliveries, off the
    event loop.

    Returns at once while another instance holds the lock. Rows another writer
    settled or another replica holds are skipped, and one monitor raising is logged
    and isolated from the batch.
    """
    now = utcnow()
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.MONITORS):
            return
        monitors = db.scalars(
            for_update_skip_locked(
                select(AgentMonitor).where(AgentMonitor.state == MonitorState.ARMED)
            )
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
        db.flush()
        _enqueue_deliveries(db)
        db.commit()


async def evaluate_monitors() -> None:
    """One evaluation pass over every armed monitor, in a worker thread."""
    await asyncio.to_thread(_evaluate_armed)


__all__ = [
    "MONITOR_MAX_TIMEOUT",
    "RUN_FIRE_STATUSES",
    "TASK_DEFAULT_TIMEOUT",
    "PendingWakes",
    "active_monitors",
    "arm_by_subject",
    "arm_monitor",
    "evaluate_monitors",
    "monitor_run_status",
    "pending_wakes",
    "to_response",
]
