"""The monitor state machine (arm, evaluate, fire, expire, clear, early wake).

An ``AgentMonitor`` watches one run id or one project's workflow clone on behalf of
a chat session. The tick's evaluate phase is the only evaluator, calling
``evaluate_armed`` once per pass, deciding run-kind monitors from the ``runs``
table (a study run also waits for its settled verdict) and clone-kind monitors from
``clone_state``. The same pass enqueues one ``delivery`` job per session with a
pending wake, which ``services/agent/resume.py`` carries into the session as a turn.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from sqlalchemy import and_, distinct, exists, or_, select, update

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.network import NetworkEntry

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
    Project,
    ProjectRole,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    StudyRun,
    utcnow,
)
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.schemas.session_events import MonitorsFrame
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.projects.workflow import clone_state

if TYPE_CHECKING:
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

CLONE_DEFAULT_TIMEOUT = timedelta(minutes=30)
# Names the clone monitor so a not-ready site can find it in `deps.monitors`.
WORKFLOW_CLONE_NAME = "workflow clone"
MONITOR_MAX_TIMEOUT = timedelta(hours=2)
# How long past `settled_at` a passing study run waits for its verify records.
DELIVERY_WAIT = timedelta(minutes=30)

# Reads a project's network entries, the live scan outside tests.
type Listing = Callable[[Session, Project], list[NetworkEntry]]

RUN_FIRE_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED}
)


class PendingWakes(NamedTuple):
    """A session's undelivered wakes: settled rows and armed rows with an early wake."""

    settled: list[AgentMonitor]
    early: list[AgentMonitor]


def _resolve_deadline(kind: MonitorKind, timeout: timedelta | None) -> datetime | None:
    if timeout is not None:
        return utcnow() + min(timeout, MONITOR_MAX_TIMEOUT)
    if kind == MonitorKind.CLONE:
        return utcnow() + CLONE_DEFAULT_TIMEOUT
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
    so a tool the model calls twice on the same run or clone never doubles up
    its delivery. ``timeout`` is capped at ``MONITOR_MAX_TIMEOUT``, and left
    unset a clone gets ``CLONE_DEFAULT_TIMEOUT`` while a run gets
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
    """Arm a watch over a run in the turn's project, or its clone by project id.

    Anything else is a 404.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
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
    if subject_id == project.id:
        return arm_monitor(
            db,
            session=session,
            kind=MonitorKind.CLONE,
            subject_id=subject_id,
            name=WORKFLOW_CLONE_NAME,
            message=f"Watching the workflow clone of project {subject_id}.",
            timeout=timeout,
        )
    msg = f"No run or workflow clone {subject_id} to monitor"
    raise NotFoundError(msg)


def monitor_run_status(db: Session, monitor: AgentMonitor) -> RunStatus | None:
    """The watched run's current status, None for a clone monitor or a run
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


def monitors_frame(db: Session, session_id: uuid.UUID) -> MonitorsFrame:
    """The session's full monitor list as a ``monitors`` frame."""
    return MonitorsFrame(monitors=active_monitors(db, [session_id]).get(session_id, []))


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
    value cannot crash the commit of a whole ``evaluate_armed`` batch.
    """
    return cast("dict[str, Any]", json.loads(json.dumps(outcome, default=str)))


def _settle(
    monitor: AgentMonitor,
    state: MonitorState,
    outcome: dict[str, Any],
    now: datetime,
) -> None:
    monitor.state = state
    monitor.outcome = json_safe(outcome)
    monitor.settled_at = now


def clear_monitor(
    monitor: AgentMonitor, outcome: dict[str, Any], now: datetime
) -> None:
    _settle(monitor, MonitorState.CLEARED, outcome, now)


def _fire(monitor: AgentMonitor, outcome: dict[str, Any], now: datetime) -> None:
    _settle(monitor, MonitorState.FIRED, outcome, now)


def _maybe_expire(
    monitor: AgentMonitor, current: dict[str, Any], now: datetime
) -> None:
    """Expire ``monitor`` once its deadline has passed, folding ``current`` into the
    outcome text.
    """
    if monitor.deadline is not None and monitor.deadline <= now:
        _settle(monitor, MonitorState.EXPIRED, {"expired": True, **current}, now)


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


def _delivery_records(
    db: Session,
    run: Run,
    study_run: StudyRun,
    listings: dict[uuid.UUID, list[NetworkEntry]],
    listing: Listing,
) -> list[dict[str, Any]]:
    """One record per verify path of `study_run` from the live listing, a path with
    no entry from this run being `converting`.

    `listings` caches `listing` per project for one evaluate pass.
    """
    if run.project_id not in listings:
        listings[run.project_id] = listing(db, run.project)
    entries = listings[run.project_id]
    records: list[dict[str, Any]] = []
    for item in study_run.verify or []:
        path = item["path"]
        entry = next(
            (
                e
                for e in entries
                # Only ready entries carry a run id, a pending or failed one has none.
                if path in (e.path, e.source_path)
                and (e.run_id == run.id or e.state != "ready")
            ),
            None,
        )
        records.append(
            {
                "path": path,
                "stage": item["stage"],
                "state": "converting" if entry is None else entry.state,
                "error": None if entry is None else entry.error,
            }
        )
    return records


def _delivery_holds(
    monitor: AgentMonitor,
    study_run: StudyRun,
    records: list[dict[str, Any]],
    now: datetime,
) -> bool:
    """Whether a record still converts and neither wait cap has passed."""
    if all(r["state"] != "converting" for r in records):
        return False
    if monitor.deadline is not None and monitor.deadline <= now:
        return False
    if study_run.settled_at is None:
        return False
    return now < study_run.settled_at + DELIVERY_WAIT


@dataclass(frozen=True)
class RunDecision:
    """What one evaluate pass writes to a run monitor, None ``state`` staying armed."""

    state: MonitorState | None
    outcome: dict[str, Any] = field(default_factory=dict)
    stamp_early: bool = False


_STAY = RunDecision(None)


def decide_run(  # noqa: PLR0911 one return per transition rule
    run: Run | None,
    study_run: StudyRun | None,
    monitor: AgentMonitor,
    now: datetime,
    records: Callable[[], list[dict[str, Any]]],
    failed_job: Callable[[], bool],
) -> RunDecision:
    """The transition of an armed run monitor, without writing anything.

    ``records`` is read only for a passing study run with verify paths, and
    ``failed_job`` only while the early wake is unstamped, each at most once.
    """
    if run is None:
        return RunDecision(MonitorState.CLEARED, {"status": "deleted"})
    if run.status is RunStatus.CANCELLED:
        return RunDecision(MonitorState.CLEARED, {"status": "CANCELLED"})
    if run.status in RUN_FIRE_STATUSES:
        # The settle job writes a verdict or a give-up row at its cap, so never expire.
        if run.study_id is not None and (
            study_run is None or study_run.verdict is None
        ):
            return _STAY
        outcome: dict[str, Any] = {
            "status": run.status.value,
            "exit_code": run.exit_code,
            "status_reason": run.status_reason,
        }
        if study_run is not None and study_run.verdict == "pass" and study_run.verify:
            # A pass holds for its verify records to convert.
            read = records()
            if _delivery_holds(monitor, study_run, read, now):
                return _STAY
            outcome["records"] = read
        return RunDecision(MonitorState.FIRED, outcome)
    stamp = monitor.early_fired_at is None and failed_job()
    if monitor.deadline is not None and monitor.deadline <= now:
        return RunDecision(
            MonitorState.EXPIRED,
            {"expired": True, "status": run.status.value},
            stamp_early=stamp,
        )
    return RunDecision(None, stamp_early=stamp)


def _apply_run_decision(
    db: Session,
    monitor: AgentMonitor,
    now: datetime,
    listings: dict[uuid.UUID, list[NetworkEntry]],
    listing: Listing,
) -> None:
    run = db.get(Run, monitor.subject_id)
    study_run = (
        db.get(StudyRun, run.id)
        if run is not None and run.study_id is not None
        else None
    )

    def records() -> list[dict[str, Any]]:
        # Only called on a fire-status study run, so both rows exist.
        return _delivery_records(
            db, cast("Run", run), cast("StudyRun", study_run), listings, listing
        )

    def failed_job() -> bool:
        live = cast("Run", run)
        return bool(
            db.scalar(
                select(
                    exists().where(
                        RunJob.run_id == live.id, RunJob.status == RunJobStatus.FAILED
                    )
                )
            )
        )

    decision = decide_run(run, study_run, monitor, now, records, failed_job)
    if decision.stamp_early:
        _stamp_early(db, monitor, now)
    if decision.state is MonitorState.CLEARED:
        clear_monitor(monitor, decision.outcome, now)
    elif decision.state is not None:
        _settle(monitor, decision.state, decision.outcome, now)


def _apply_clone_decision(db: Session, monitor: AgentMonitor, now: datetime) -> None:
    project = db.get(Project, monitor.subject_id)
    if project is None:
        clear_monitor(monitor, {"state": "missing"}, now)
        return
    state, error = clone_state(db, project)
    if state == "ready":
        _fire(monitor, {"state": "ready", "sha": project.workflow_sha}, now)
    elif state == "failed":
        _fire(monitor, {"state": "failed", "error": error}, now)
    elif state == "cloning":
        _maybe_expire(monitor, {"state": "cloning"}, now)
    else:
        clear_monitor(monitor, {"state": "absent"}, now)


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


def live_entries(db: Session, project: Project) -> list[NetworkEntry]:
    """The project's network entries from a live scan."""
    return scan(db, project, live=True).entries


def evaluate_armed(*, listing: Listing = live_entries) -> set[uuid.UUID]:
    """Write every armed monitor's transition and enqueue the deliveries, off the
    event loop, and return the sessions whose monitors changed state.

    `listing` reads a project's network entries for the delivery wait.

    Returns an empty set at once while another instance holds the lock. Rows another
    writer settled or another replica holds are skipped, and one monitor raising is
    logged and isolated from the batch.
    """
    now = utcnow()
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.MONITORS):
            return set()
        monitors = db.scalars(
            for_update_skip_locked(
                select(AgentMonitor).where(AgentMonitor.state == MonitorState.ARMED)
            )
        ).all()
        changed: set[uuid.UUID] = set()
        listings: dict[uuid.UUID, list[NetworkEntry]] = {}
        for monitor in monitors:
            try:
                if monitor.kind == MonitorKind.RUN:
                    _apply_run_decision(db, monitor, now, listings, listing)
                else:
                    _apply_clone_decision(db, monitor, now)
                if monitor.state != MonitorState.ARMED:
                    changed.add(monitor.session_id)
            except Exception:
                logger.warning(
                    "Monitor evaluation failed",
                    extra={"monitor_id": str(monitor.id)},
                    exc_info=True,
                )
        db.flush()
        _enqueue_deliveries(db)
        db.commit()
    return changed


__all__ = [
    "CLONE_DEFAULT_TIMEOUT",
    "MONITOR_MAX_TIMEOUT",
    "RUN_FIRE_STATUSES",
    "WORKFLOW_CLONE_NAME",
    "PendingWakes",
    "active_monitors",
    "arm_by_subject",
    "arm_monitor",
    "evaluate_armed",
    "monitor_run_status",
    "pending_wakes",
    "to_response",
]
