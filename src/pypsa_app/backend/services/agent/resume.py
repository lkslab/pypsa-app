"""Deliver a settled monitor's outcome into its session as a fresh turn.

``services/agent/monitors.py`` owns the state machine that decides when a
watched run or task fires, expires or clears and claims each session's
settled monitors as a ``Delivery``. This module only carries one claimed
delivery into its session, as one ``event`` message plus a fresh
``streaming`` assistant row, and starts the turn.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult

    from pypsa_app.backend.schemas.agent import MonitorOutcomeStatus
    from pypsa_app.backend.services.agent.monitors import Delivery
    from pypsa_app.backend.services.agent.turn_spec import TurnSpec
    from pypsa_app.backend.services.agent.turns import TurnRegistry

from pypsa_app.backend.database import new_session
from pypsa_app.backend.liveness import current_instance_id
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
    unclaim_delivery,
)
from pypsa_app.backend.services.agent.turn_open import (
    TurnInProgressError,
    open_spec,
    start_turn,
)

logger = logging.getLogger(__name__)


def _task_failure(outcome: dict[str, Any]) -> tuple[bool, str | None]:
    """Whether a fired task-kind outcome counts as failed, and its error, the
    same rule ``_task_outcome_text`` applies: the top-level ``error`` on the
    FAILURE path, ``result.error`` on the result-status path (a Prefect task
    that caught its own exception into a ``TaskResultResponse`` while the
    flow run itself completed)."""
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


def _prepare_delivery(delivery: Delivery, message_id: uuid.UUID) -> TurnSpec | None:
    """Build the event message and turn-opening spec for one delivery,
    ``start_turn``'s open step, run in a thread.

    Once the core succeeds, stamps ``delivered_message_id`` on every claimed
    monitor to the event row's own id, in the same commit that persists it --
    the pending list (``active_monitors``) drops a monitor exactly here, not
    merely on settling.

    Returns None when the session was deleted in the window between claiming
    and this call, when a streaming row already occupies it (a user message
    opened its own turn in that same window, caught by the core's own
    ``TurnInProgressError``), or when building the turn's context fails. The
    core only flushes, never commits, so either failure leaves nothing
    committed here to clean up beyond un-claiming the monitors. A failure
    before the core is even reached propagates instead, for
    ``start_resume_turn``'s own catch to un-claim.
    """
    with new_session() as db:
        session = db.get(AgentSession, delivery.session_id)
        if session is None:
            return None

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
            spec = open_spec(db, session, event_row, prompt=text, message_id=message_id)
        except TurnInProgressError:
            db.rollback()
            reset_delivered(db, delivery.monitor_ids)
            db.commit()
            return None
        except Exception:
            logger.warning(
                "Delivery context build failed for session %s, un-claiming",
                delivery.session_id,
                exc_info=True,
            )
            db.rollback()
            reset_delivered(db, delivery.monitor_ids)
            db.commit()
            return None

        # Guarded on this instance still holding the claim: a reaper that gave
        # the monitors to someone else in the meantime matches fewer rows.
        stamped = db.execute(
            update(AgentMonitor)
            .where(
                AgentMonitor.id.in_([monitor.id for monitor in ordered]),
                AgentMonitor.claimed_by_instance_id == current_instance_id(),
                AgentMonitor.delivered_message_id.is_(None),
            )
            .values(delivered_message_id=event_row.id)
            .execution_options(synchronize_session=False)
        )
        if cast("CursorResult[Any]", stamped).rowcount < len(ordered):
            # Not un-claimed: another instance may hold the monitors now.
            logger.warning(
                "Delivery claim was lost for session %s, dropping the turn",
                delivery.session_id,
                extra={"session_id": str(delivery.session_id)},
            )
            db.rollback()
            return None
        db.commit()
        return spec


async def start_resume_turn(delivery: Delivery, turns: TurnRegistry) -> None:
    """Carry ``delivery`` into its session through ``start_turn``, contained
    so it cannot kill reconcile.

    A raised failure happened before anything committed, so un-claiming the
    monitors is all the cleanup there is.
    """
    try:
        await start_turn(turns, partial(_prepare_delivery, delivery))
    except Exception:
        logger.warning(
            "Delivery preparation failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        await asyncio.to_thread(unclaim_delivery, delivery.monitor_ids)
