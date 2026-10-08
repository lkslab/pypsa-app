"""The monitor state machine (arm, evaluate, expire, claim).

An ``AgentMonitor`` watches one Prefect flow-run id on behalf of a chat
session, either a run's own id (kind ``run``) or a background task's (kind
``task``). Nothing polls on its own, the reconcile tick
(``run_sync_interval``) is the only evaluator, calling ``evaluate_monitors``
once per pass. Run-kind monitors are decided from the ``runs`` table alone,
task-kind monitors go through ``tasks/dispatch.status_from_flow_run``, the
same Prefect-state mapping the task-status poll route uses, so no second
mapping exists.

``claim_deliveries`` then hands each session's settled (fired or expired)
monitors to ``services/agent/resume.py`` as one ``Delivery``, which actually
carries the outcome into the session as a turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from prefect import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from prefect.client.schemas.objects import StateType
from sqlalchemy import and_, func, or_, select, update

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from prefect.client.schemas.objects import FlowRun
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MessageStatus,
    MonitorKind,
    MonitorState,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    TaskOwner,
    utcnow,
)
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.services.agent.bundle import settle_bundle_run
from pypsa_app.backend.services.agent.handover import complete_study
from pypsa_app.backend.services.projects.workdir import run_label
from pypsa_app.backend.services.refs import network_ref
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.failures import failed_jobs_block
from pypsa_app.backend.services.runs.record import exception_line, failed_jobs_of
from pypsa_app.backend.tasks.dispatch import status_from_flow_run

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)

TASK_DEFAULT_TIMEOUT = timedelta(minutes=30)
MONITOR_MAX_TIMEOUT = timedelta(hours=2)
# Sorts a FAILED job with no `finished_at` first-never, as in `failed_jobs_of`.
_EPOCH = datetime(1970, 1, 1)  # noqa: DTZ001 naive, matching the TIMESTAMP columns

RUN_FIRE_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED}
)
# The flow-run states after which a run's outputs are on the hub: the run
# flow's `finalize` pulls a remote backend's results and is its last task,
# so the row's terminal status (written by `monitor` the moment the job
# exits) runs ahead of the files the settlement reads. A run monitor fires
# only once the flow run itself has ended; an unknown flow run (Prefect no
# longer has it) cannot be waited on and fires as the row says.
_FLOW_FINAL_STATES = frozenset(
    {StateType.COMPLETED, StateType.FAILED, StateType.CRASHED, StateType.CANCELLED}
)

# read_flow_runs is capped by the server's own default page limit, chunking
# mirrors reconcile's own batching for the same reason.
_FLOW_RUN_QUERY_BATCH = 200

_LOG_TAIL_LINES = 30
_LOG_TAIL_MAX_BYTES = 4000
_LOG_READ_WINDOW = _LOG_TAIL_MAX_BYTES * 8
_LOGS_UNAVAILABLE = "logs unavailable"
FAILURE_STATUSES = frozenset({RunStatus.FAILED, RunStatus.CRASHED})
_RESULT_JSON_CAP = 2000

# A task-kind monitor's decision, computed on the event loop (it needs a
# Prefect read) and applied to the row afterwards in a thread (it needs the
# DB). `armed` means no transition this pass, and the caller decides whether
# the deadline has since passed.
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
    session: AgentSession,
    user: User,
    project: Project,
    subject_id: uuid.UUID,
    timeout: timedelta | None,
) -> AgentMonitor:
    """Arm a watch over ``subject_id`` on the caller's own say-so, for a run
    or task the session did not itself start (a UI-started run, or a task
    queued by an earlier turn).

    Resolves the kind from the id alone. A ``runs`` row with that id in the
    turn's project is a run (its own linkage to this session is not
    required, since the model may watch a run a human started), otherwise a
    ``TaskOwner`` row for the turn's user is a task, neither is a 404.
    """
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
    owner_id = db.scalar(
        select(TaskOwner.user_id).where(TaskOwner.task_id == str(subject_id))
    )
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


def armed_subject_ids(
    db: Session, *, user: User, subject_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """The subset of ``subject_ids`` an ARMED monitor on one of ``user``'s own
    sessions watches, for marking rows a listing shows as monitored.

    One indexed join from ``AgentMonitor`` to ``AgentSession`` scoped to the
    user, no query at all when ``subject_ids`` is empty.
    """
    if not subject_ids:
        return set()
    rows = db.scalars(
        select(AgentMonitor.subject_id)
        .join(AgentSession, AgentSession.id == AgentMonitor.session_id)
        .where(
            AgentSession.user_id == user.id,
            AgentMonitor.state == MonitorState.ARMED,
            AgentMonitor.subject_id.in_(subject_ids),
        )
    ).all()
    return set(rows)


def clear_subject_monitors(db: Session, subject_id: uuid.UUID) -> int:
    """Settle every ARMED monitor on ``subject_id``, across all sessions, to
    CLEARED with a REVOKED outcome, for the task-cancel path.

    Does not commit, the caller (``cancel_task``) commits once alongside its
    own cancellation write.
    """
    monitors = db.scalars(
        select(AgentMonitor).where(
            AgentMonitor.subject_id == subject_id,
            AgentMonitor.state == MonitorState.ARMED,
        )
    ).all()
    now = utcnow()
    for monitor in monitors:
        _clear(monitor, {"state": "REVOKED"}, now)
    return len(monitors)


def _json_safe(outcome: dict[str, Any]) -> dict[str, Any]:
    """Coerce ``outcome`` to plain JSON before it reaches the JSON column.

    A task-kind outcome carries a flow's persisted ``TaskResult`` almost
    verbatim (``_decide_task_monitor``), so a value that slipped past that
    boundary as something other than plain JSON (a stray ``UUID``, say)
    would otherwise only surface as a crash at commit time here, taking the
    whole ``evaluate_monitors`` batch down with it. ``default=str`` is the
    same fallback ``_task_success_text`` already applies to a task's result.
    """
    return cast("dict[str, Any]", json.loads(json.dumps(outcome, default=str)))


def _fire(monitor: AgentMonitor, outcome: dict[str, Any], now: datetime) -> None:
    monitor.state = MonitorState.FIRED
    monitor.outcome = _json_safe(outcome)
    monitor.settled_at = now


def _clear(monitor: AgentMonitor, outcome: dict[str, Any], now: datetime) -> None:
    monitor.state = MonitorState.CLEARED
    monitor.outcome = _json_safe(outcome)
    monitor.settled_at = now


def _maybe_expire(
    monitor: AgentMonitor, current: dict[str, Any], now: datetime
) -> None:
    """Expire ``monitor`` only once its deadline has passed, a no-op otherwise.

    ``current`` is whatever this pass observed (a run's status, or a task's
    Prefect-mapped state), folded into the expiry outcome so the model-facing
    text can still say what the subject was doing when the watch gave up.
    """
    if monitor.deadline is not None and monitor.deadline <= now:
        monitor.state = MonitorState.EXPIRED
        monitor.outcome = _json_safe({"expired": True, **current})
        monitor.settled_at = now


def _select_armed_monitors() -> list[tuple[uuid.UUID, MonitorKind, uuid.UUID]]:
    """Blocking DB read, run off the event loop by the caller."""
    with new_session() as db:
        rows = db.execute(
            select(AgentMonitor.id, AgentMonitor.kind, AgentMonitor.subject_id).where(
                AgentMonitor.state == MonitorState.ARMED
            )
        ).all()
        return [(row.id, row.kind, row.subject_id) for row in rows]


async def _read_flow_runs(ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, FlowRun]:
    """Every id's flow run, batched under the server's page cap.

    Mirrors ``reconcile._read_flow_runs``, no DB session is open while
    this awaits.
    """
    by_id: dict[uuid.UUID, FlowRun] = {}
    async with get_client() as client:
        for start in range(0, len(ids), _FLOW_RUN_QUERY_BATCH):
            batch = list(ids[start : start + _FLOW_RUN_QUERY_BATCH])
            flow_runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=batch)),
                limit=len(batch),
            )
            by_id.update({flow_run.id: flow_run for flow_run in flow_runs})
    return by_id


async def _decide_task_monitor(
    subject_id: uuid.UUID, flow_run: FlowRun | None
) -> _TaskDecision:
    """What a task-kind monitor's subject reports this pass, via the one
    Prefect-state mapping (``status_from_flow_run``) the task-status route
    itself uses. A flow run Prefect no longer knows about reads as still
    pending, same as a poll on a not-yet-visible or long-vacuumed task id.
    """
    if flow_run is None:
        return "armed", {"state": "PENDING"}
    status = await status_from_flow_run(str(subject_id), flow_run)
    if status.state == "SUCCESS":
        return "fire", {"state": "SUCCESS", "result": status.result}
    if status.state == "FAILURE":
        return "fire", {"state": "FAILURE", "error": status.error}
    if status.state == "REVOKED":
        return "clear", {"state": "REVOKED"}
    return "armed", {"state": status.state}


def _outputs_pulled(flow_run: FlowRun | None) -> bool:
    """Whether a run's flow has ended, so `finalize` has pulled its outputs.

    Unknown to Prefect means nothing to wait on.
    """
    return flow_run is None or flow_run.state_type in _FLOW_FINAL_STATES


def _apply_run_decision(
    db: Session, monitor: AgentMonitor, now: datetime, *, outputs_pulled: bool = True
) -> None:
    run = db.get(Run, monitor.subject_id)
    if run is None:
        _clear(monitor, {"status": "deleted"}, now)
        return
    if run.status is RunStatus.CANCELLED:
        _clear(monitor, {"status": "CANCELLED"}, now)
        return
    if run.status in RUN_FIRE_STATUSES and not outputs_pulled:
        # The row settled, the files are still in flight: next pass.
        _maybe_expire(monitor, {"status": run.status.value, "pulling": True}, now)
        return
    if run.status in RUN_FIRE_STATUSES:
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


def _fire_early_failure(
    db: Session, monitor: AgentMonitor, run: Run, snakemake_job_id: int, now: datetime
) -> None:
    """Deliver a live run's first failed job once, through a FIRED sibling row.

    The watch itself stays armed for the terminal status, so the sibling rides
    the ordinary claim/delivery/heal path unchanged.
    """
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
        _clear(monitor, payload, now)
    else:
        _maybe_expire(monitor, payload, now)


def _apply_monitor_updates(
    ids: list[uuid.UUID],
    task_decisions: dict[uuid.UUID, _TaskDecision],
    pulling: frozenset[uuid.UUID] = frozenset(),
) -> None:
    """Write every row's transition, run off the event loop by the caller.

    Re-selects the rows fresh and re-checks each is still armed, since a row
    another writer settled between the select and this write must be left
    alone. One monitor's evaluation raising is isolated from the rest of the
    batch, logged at WARNING with the monitor id. `pulling` names the run
    subjects whose flow is still finalizing, held back from firing.
    """
    now = utcnow()
    with new_session() as db:
        monitors = db.scalars(
            select(AgentMonitor).where(
                AgentMonitor.id.in_(ids), AgentMonitor.state == MonitorState.ARMED
            )
        ).all()
        for monitor in monitors:
            try:
                if monitor.kind == MonitorKind.RUN:
                    _apply_run_decision(
                        db,
                        monitor,
                        now,
                        outputs_pulled=monitor.subject_id not in pulling,
                    )
                    continue
                decision = task_decisions.get(monitor.id)
                if decision is not None:
                    _apply_task_decision(monitor, decision, now)
                else:
                    # The decide step raised for this monitor and logged its
                    # own warning; still check the deadline so a raising
                    # subject cannot dodge expiry forever.
                    _maybe_expire(monitor, {"state": "unknown"}, now)
            except Exception:
                logger.warning(
                    "Monitor evaluation failed",
                    extra={"monitor_id": str(monitor.id)},
                    exc_info=True,
                )
        db.commit()


async def evaluate_monitors() -> None:
    """One evaluation pass over every armed monitor.

    Three steps, none holding a DB session across the Prefect read. Select
    the armed rows (thread), read the task-kind subjects' flow runs and
    decide their fate (this coroutine, no session open), then write every
    transition back (thread, re-checking each row is still armed first).
    """
    armed = await asyncio.to_thread(_select_armed_monitors)
    if not armed:
        return

    # A task's subject is its flow-run id; a run's subject is its row id,
    # which is its flow-run id too (the run flow loads its own row), read
    # here to hold a settled row back until its flow has finalized.
    task_subject_ids = [
        subject_id for _id, kind, subject_id in armed if kind == MonitorKind.TASK
    ]
    run_subject_ids = [
        subject_id for _id, kind, subject_id in armed if kind == MonitorKind.RUN
    ]
    subject_ids = task_subject_ids + run_subject_ids
    flow_runs_by_id = await _read_flow_runs(subject_ids) if subject_ids else {}
    pulling = frozenset(
        subject_id
        for subject_id in run_subject_ids
        if not _outputs_pulled(flow_runs_by_id.get(subject_id))
    )

    task_decisions: dict[uuid.UUID, _TaskDecision] = {}
    for monitor_id, kind, subject_id in armed:
        if kind != MonitorKind.TASK:
            continue
        try:
            task_decisions[monitor_id] = await _decide_task_monitor(
                subject_id, flow_runs_by_id.get(subject_id)
            )
        except Exception:
            logger.warning(
                "Task monitor evaluation failed",
                extra={"monitor_id": str(monitor_id)},
                exc_info=True,
            )

    await asyncio.to_thread(
        _apply_monitor_updates, [entry[0] for entry in armed], task_decisions, pulling
    )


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
    values: dict[str, Any] = {"delivered_at": now}
    if delivered_message_id is not None:
        values["delivered_message_id"] = delivered_message_id
    result = db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id == monitor_id, AgentMonitor.delivered_at.is_(None))
        .values(**values)
    )
    return cast("CursorResult[Any]", result).rowcount > 0


def reset_delivered(db: Session, monitor_ids: list[uuid.UUID]) -> None:
    """Reset ``delivered_at`` and ``delivered_message_id`` back to NULL for
    exactly ``monitor_ids``, the failure-path mirror of ``_claim_delivered``
    (and of ``_prepare_delivery``'s own ``delivered_message_id`` write).

    Narrowed to this delivery's own ids, same as the claim it undoes, so a
    monitor another delivery has since claimed in the meantime is left
    alone. Caller commits.
    """
    db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id.in_(monitor_ids))
        .values(delivered_at=None, delivered_message_id=None)
    )


def unclaim_delivery(monitor_ids: list[uuid.UUID]) -> None:
    """Un-claim ``monitor_ids`` from a fresh session, run in a thread, for
    ``start_resume_turn`` when its delivery failed before committing."""
    with new_session() as db:
        reset_delivered(db, monitor_ids)
        db.commit()


def heal_half_claimed_monitors() -> int:
    """Release every monitor claimed but never delivered, run once at startup.

    A crash between ``claim_deliveries`` and ``_prepare_delivery``'s commit
    leaves ``delivered_at`` set without ``delivered_message_id``, and nothing
    claims it again. At startup no delivery is in flight, so every such row is
    stranded. Returns the count released.

    Sound only for a single API process, like ``heal_orphaned_streaming``.
    """
    with new_session() as db:
        result = db.execute(
            update(AgentMonitor)
            .where(
                AgentMonitor.delivered_at.is_not(None),
                AgentMonitor.delivered_message_id.is_(None),
            )
            .values(delivered_at=None)
        )
        db.commit()
        return cast("CursorResult[Any]", result).rowcount


def _has_streaming_message(db: Session, session_id: uuid.UUID) -> bool:
    """A cheap pre-filter: whether ``session_id`` has any streaming row.

    Not the guard against a colliding resume turn, that is the partial
    unique index on ``agent_messages`` (``_prepare_delivery``'s commit hits
    it and defers). This only spares an obviously-live session the cost of
    building its delivery, without loading every message's stored
    transcript the way scanning ``session.messages`` would.
    """
    return (
        db.scalar(
            select(AgentMessage.id)
            .where(
                AgentMessage.session_id == session_id,
                AgentMessage.status == MessageStatus.STREAMING,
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

    A bundle run settles, and may hand the study over, before the imported
    networks are read: the handover promotes them, and ``run.networks`` is a
    view over ``Network.source_run_id`` that reloads after its commit. The
    console tail only shows when no failed job carries an exception.
    """
    bundle_lines: list[str] = []
    if run.kind == "bundle":
        settled = settle_bundle_run(db, run)
        bundle_lines = ["", settled.text]
        handover = complete_study(db, run, settled)
        if handover is not None:
            bundle_lines.append(handover)
    networks = run.networks
    listed = (
        ", ".join(f"{network_ref(n.id)} ({n.name})" for n in networks)
        if networks
        else "none"
    )
    status_line = f"Run {run.id} finished with status {run.status.value}"
    if run.exit_code is not None:
        status_line += f" (exit code {run.exit_code})"
    lines = [f"{status_line}.", f"Imported networks: {listed}", *bundle_lines]
    if run.status in FAILURE_STATUSES:
        failed = failed_jobs_of(run)
        block = failed_jobs_block(run.project, failed)
        if block is not None:
            lines += ["", block]
        if not any(exception_line(job.traceback) for job in failed):
            lines += ["", "Recent logs:", log_tail(run)]
        lines += [
            "",
            f"Call diagnose_run({run.id}) to find the cause and prepare a fix.",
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
    result = outcome.get("result")
    if isinstance(result, dict) and result.get("status") == "error":
        return (
            f"Task {monitor.name} ({monitor.subject_id}) failed: {result.get('error')}"
        )
    return _task_success_text(monitor, result)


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
    "armed_subject_ids",
    "claim_deliveries",
    "clear_subject_monitors",
    "evaluate_monitors",
    "monitor_context",
    "outcome_text",
    "reset_delivered",
    "to_response",
    "unclaim_delivery",
]
