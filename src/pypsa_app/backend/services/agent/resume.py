"""Deliver settled monitors into their session: the ``delivery`` job and the fold.

``services/agent/monitors.py`` decides when a watched run or task fires, expires,
clears or wakes early and enqueues one ``delivery`` job per session with a pending
wake. ``deliver`` is that job's body: one ``event`` message carrying every pending
note, a fresh ``queued`` assistant row and its ``turn`` job. ``monitor_context`` is the
fold a turn the user opens first calls, carrying the same notes in its own prompt.

The monitor columns the delivery stamps (``delivered_message_id`` and
``early_delivered_message_id``) are written here and in ``monitors.py`` only.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.inloop import JobRef, JobSignals
    from pypsa_app.backend.schemas.agent import MonitorOutcomeStatus

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
)
from pypsa_app.backend.services.agent.monitors import pending_wakes
from pypsa_app.backend.services.agent.outcomes import (
    early_wake_text,
    outcome_text,
    task_failure,
)
from pypsa_app.backend.services.agent.turn_open import open_spec

logger = logging.getLogger(__name__)


def _ref_status(monitor: AgentMonitor, *, failed: bool) -> MonitorOutcomeStatus:
    if monitor.state == MonitorState.EXPIRED:
        return "timed_out"
    if monitor.state == MonitorState.CLEARED:
        return "cancelled"
    return "failed" if failed else "finished"


def _ref_part(monitor: AgentMonitor) -> dict[str, Any]:
    """One ref part for a settled monitor, dispatched on its kind.

    A run monitor keeps its unchanged ``run-ref`` shape since the client
    resolves the run itself. A task monitor carries its outcome so a
    chip can render in every settled state.
    """
    if monitor.kind == MonitorKind.RUN:
        return {
            "type": "run-ref",
            "run_id": str(monitor.subject_id),
            "name": monitor.name,
        }
    outcome = cast("dict[str, Any]", monitor.outcome or {})
    started_at = monitor.created_at.isoformat()
    finished_at = monitor.settled_at.isoformat() if monitor.settled_at else None
    failed, error = task_failure(outcome)
    return {
        "type": "task-ref",
        "task_id": str(monitor.subject_id),
        "name": monitor.name,
        "status": _ref_status(monitor, failed=failed),
        "error": error,
        "started_at": started_at,
        "finished_at": finished_at,
    }


def _note(db: Session, monitor: AgentMonitor, *, early: bool) -> str:
    """One monitor's note, degraded to a pointer line when its rendering raises."""
    try:
        return early_wake_text(db, monitor) if early else outcome_text(db, monitor)
    except Exception:
        logger.warning(
            "Monitor note could not render",
            extra={"monitor_id": str(monitor.id)},
            exc_info=True,
        )
        return (
            f"Monitor {monitor.id} on {monitor.kind} {monitor.name} "
            f"({monitor.subject_id}) settled; "
            "call get_run_status or monitor for details."
        )


def _stamp(
    db: Session,
    monitor_ids: list[uuid.UUID],
    message_id: uuid.UUID,
    *,
    early: bool,
) -> list[uuid.UUID]:
    """Stamp ``message_id`` on each of ``monitor_ids`` still unstamped, returning the
    ids this call stamped. The caller commits."""
    column = (
        AgentMonitor.early_delivered_message_id
        if early
        else AgentMonitor.delivered_message_id
    )
    values = (
        {"early_delivered_message_id": message_id}
        if early
        else {"delivered_message_id": message_id}
    )
    return list(
        db.scalars(
            update(AgentMonitor)
            .where(AgentMonitor.id.in_(monitor_ids), column.is_(None))
            .values(**values)
            .returning(AgentMonitor.id)
            .execution_options(synchronize_session=False)
        )
    )


def deliver(session_id: uuid.UUID) -> None:
    """Carry ``session_id``'s pending wakes into it as one event message, and close
    its ``delivery`` job.

    A gone session, nothing pending, or an open row already in the session only
    closes the job: the queued turn's fold carries the notes. Any other failure
    propagates (leaving the session rolls back), so the lapsed lease retries.
    """
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        wakes = pending_wakes(db, session_id)
        if session is None or not (wakes.settled or wakes.early):
            jobs.mark_done(db, "delivery", session_id)
            db.commit()
            return

        lines = [_note(db, monitor, early=False) for monitor in wakes.settled]
        lines += [_note(db, monitor, early=True) for monitor in wakes.early]
        parts: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(lines)}]
        parts += [_ref_part(monitor) for monitor in wakes.settled]

        # An "event" turn, a system-styled chat row the model still reads as user.
        event_row = AgentMessage(
            session_id=session.id,
            role="event",
            parts={"version": 1, "parts": parts},
        )
        try:
            open_spec(db, session, event_row, message_id=uuid.uuid4())
        except ConflictError:
            db.rollback()
            jobs.mark_done(db, "delivery", session_id)
            db.commit()
            return
        _stamp(db, [m.id for m in wakes.settled], event_row.id, early=False)
        _stamp(db, [m.id for m in wakes.early], event_row.id, early=True)
        jobs.mark_done(db, "delivery", session_id)
        db.commit()


async def run_delivery(job: JobRef, signals: JobSignals) -> None:
    """The in-loop runner of a claimed ``delivery`` job."""
    del signals
    await asyncio.to_thread(deliver, job.ref_id)


def monitor_context(
    db: Session, session: AgentSession, *, delivered_message_id: uuid.UUID
) -> dict[str, Any]:
    """The turn-opening ``MonitorContext`` shape for ``session``: every still armed
    row plus one note per wake no event message has carried yet.

    The pending wakes and the session's cleared undelivered rows are stamped with
    ``delivered_message_id``, the turn's own prompt row, through guarded updates, so
    a row a delivery stamped in the same window is skipped rather than noted twice.
    Runs no subprocess and does not commit, the opening turn's commit covers the
    stamps.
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

    wakes = pending_wakes(db, session.id)
    cleared = db.scalars(
        select(AgentMonitor).where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.state == MonitorState.CLEARED,
            AgentMonitor.delivered_message_id.is_(None),
        )
    ).all()
    settled = sorted([*wakes.settled, *cleared], key=lambda m: m.created_at)
    won = set(_stamp(db, [m.id for m in settled], delivered_message_id, early=False))
    won_early = set(
        _stamp(db, [m.id for m in wakes.early], delivered_message_id, early=True)
    )
    notes = [_note(db, m, early=False) for m in settled if m.id in won]
    notes += [_note(db, m, early=True) for m in wakes.early if m.id in won_early]
    return {"armed": armed, "notes": notes}


__all__ = ["deliver", "monitor_context", "run_delivery"]
