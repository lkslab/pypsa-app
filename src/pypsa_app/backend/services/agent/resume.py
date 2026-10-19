"""Deliver a settled monitor's outcome into its session as a fresh turn.

``services/agent/monitors.py`` owns the state machine that decides when a
watched run or task fires, expires or clears and claims each session's
settled monitors as a ``Delivery``. This module only carries one claimed
delivery into its session, as one ``event`` message plus a fresh
``queued`` assistant row and its `turn` job.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.schemas.agent import MonitorOutcomeStatus
    from pypsa_app.backend.services.agent.monitors import Delivery

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
)
from pypsa_app.backend.services.agent.monitors import (
    outcome_text,
    reset_delivered,
    stamp_delivered,
    unclaim_delivery,
)
from pypsa_app.backend.services.agent.turn_open import (
    open_spec,
    start_turn,
)

logger = logging.getLogger(__name__)


def _task_failure(outcome: dict[str, Any]) -> tuple[bool, str | None]:
    """Whether a fired task-kind outcome counts as failed, and its error, by the rule
    ``_task_outcome_text`` applies.
    """
    if outcome.get("state") == "FAILURE":
        return True, outcome.get("error")
    result = outcome.get("result")
    if isinstance(result, dict) and result.get("status") == "error":
        return True, result.get("error")
    return False, None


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
    failed, error = _task_failure(outcome)
    return {
        "type": "task-ref",
        "task_id": str(monitor.subject_id),
        "name": monitor.name,
        "status": _ref_status(monitor, failed=failed),
        "error": error,
        "started_at": started_at,
        "finished_at": finished_at,
    }


def _prepare_delivery(delivery: Delivery, message_id: uuid.UUID) -> bool:
    """Open the event message and queued reply of one delivery.

    Stamps ``delivered_message_id`` on every claimed monitor in the same commit,
    which is what drops it from ``active_monitors``. Returns False when the
    session is gone or already has an open row.
    """
    with new_session() as db:
        session = db.get(AgentSession, delivery.session_id)
        if session is None:
            return False

        delivered_monitors = db.scalars(
            select(AgentMonitor).where(AgentMonitor.id.in_(delivery.monitor_ids))
        ).all()
        by_id = {monitor.id: monitor for monitor in delivered_monitors}
        ordered = [by_id[mid] for mid in delivery.monitor_ids if mid in by_id]

        text = "\n\n".join(outcome_text(db, monitor) for monitor in ordered)
        parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
        parts += [_ref_part(monitor) for monitor in ordered]

        # An "event" turn, a system-styled chat row the model still reads as user.
        event_row = AgentMessage(
            session_id=session.id,
            role="event",
            parts={"version": 1, "parts": parts},
        )
        try:
            open_spec(db, session, event_row, message_id=message_id)
        except ConflictError:
            db.rollback()
            reset_delivered(db, delivery.monitor_ids)
            db.commit()
            return False
        except Exception:
            logger.warning(
                "Delivery could not open for session %s, un-claiming",
                delivery.session_id,
                exc_info=True,
            )
            db.rollback()
            reset_delivered(db, delivery.monitor_ids)
            db.commit()
            return False

        if not stamp_delivered(db, [monitor.id for monitor in ordered], event_row.id):
            # Not un-claimed: another instance may hold the monitors now.
            logger.warning(
                "Delivery claim was lost for session %s, dropping the turn",
                delivery.session_id,
                extra={"session_id": str(delivery.session_id)},
            )
            db.rollback()
            return False
        db.commit()
        return True


def start_resume_turn(delivery: Delivery) -> None:
    """Carry ``delivery`` into its session, never killing reconcile.

    A failure precedes any commit, so un-claiming the monitors is all the cleanup.
    """
    try:
        start_turn(partial(_prepare_delivery, delivery))
    except Exception:
        logger.warning(
            "Delivery preparation failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        unclaim_delivery(delivery.monitor_ids)
