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
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from sqlalchemy import delete, select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.agent import MonitorOutcomeStatus
    from pypsa_app.backend.services.agent.monitors import Delivery
    from pypsa_app.backend.services.agent.turns import TurnRegistry

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    utcnow,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context, outcome_text
from pypsa_app.backend.services.agent.subagents import subagent_block
from pypsa_app.backend.services.projects.workdir import project_dir

logger = logging.getLogger(__name__)


def heal_orphaned_streaming() -> int:
    """Settle every streaming message to interrupted, run once at startup.

    A hard process death skips a turn's persist step, stranding its row at
    status "streaming" with its in-memory buffer gone. ``claim_deliveries``
    then skips that session for good, since a streaming row reads as a turn
    still live in it. At startup no turn is live yet, so every streaming row
    is provably orphaned and safe to settle. Returns the count healed.

    Sound only for a single API process, with more than one worker a sibling
    may be genuinely streaming, so liveness must move off the in-memory
    buffer first.
    """
    with new_session() as db:
        result = db.execute(
            update(AgentMessage)
            .where(AgentMessage.status == "streaming")
            .values(status="interrupted", completed_at=utcnow())
        )
        db.commit()
        return cast("CursorResult[Any]", result).rowcount


def _task_ref_failed(outcome: dict[str, Any]) -> bool:
    """Whether a fired task-kind outcome counts as failed, the same rule
    ``_task_outcome_text`` applies."""
    if outcome.get("state") == "FAILURE":
        return True
    result = outcome.get("result")
    return isinstance(result, dict) and result.get("status") == "error"


def _task_ref_error(outcome: dict[str, Any]) -> Any:
    """The task-kind outcome's error, mirroring ``_task_outcome_text``: the
    top-level ``error`` on the FAILURE path, ``result.error`` on the
    result-status path (a Prefect task that caught its own exception into a
    ``TaskResultResponse`` while the flow run itself completed)."""
    if outcome.get("state") == "FAILURE":
        return outcome.get("error")
    result = outcome.get("result")
    if isinstance(result, dict) and result.get("status") == "error":
        return result.get("error")
    return None


def _subagent_ref_failed(outcome: dict[str, Any]) -> bool:
    """Whether a fired subagent-kind outcome counts as failed."""
    envelope = outcome.get("envelope") or {}
    return isinstance(envelope.get("error"), str)


def _ref_status(monitor: AgentMonitor, *, failed: bool) -> MonitorOutcomeStatus:
    if monitor.state == MonitorState.EXPIRED:
        return "timed_out"
    if monitor.state == MonitorState.CLEARED:
        return "cancelled"
    return "failed" if failed else "finished"


def _ref_part(monitor: AgentMonitor) -> dict[str, Any]:
    """One ref part for a settled monitor, dispatched on its kind.

    A run monitor keeps its unchanged ``run-ref`` shape since the client
    resolves the run itself. A task or subagent monitor carries its outcome
    so a chip can render in every settled state.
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
    if monitor.kind == MonitorKind.TASK:
        status = _ref_status(monitor, failed=_task_ref_failed(outcome))
        return {
            "type": "task-ref",
            "task_id": str(monitor.subject_id),
            "name": monitor.name,
            "status": status,
            "error": _task_ref_error(outcome),
            "started_at": started_at,
            "finished_at": finished_at,
        }
    status = _ref_status(monitor, failed=_subagent_ref_failed(outcome))
    envelope = outcome.get("envelope")
    return {
        "type": "subagent-ref",
        "session_id": outcome.get("child_session_id"),
        "name": monitor.name,
        "status": status,
        "error": (envelope or {}).get("error"),
        "envelope": envelope,
        "started_at": started_at,
        "finished_at": finished_at,
    }


class _Prepared(NamedTuple):
    """A successfully built delivery: the kwargs for ``TurnRegistry.start``
    plus the event message's own id (not one of ``kwargs``, which is spread
    verbatim into ``start``), needed only to delete the pair if ``start``
    itself then fails.
    """

    kwargs: dict[str, Any]
    event_message_id: uuid.UUID


def _reset_delivered(db: Session, monitor_ids: list[uuid.UUID]) -> None:
    """Reset ``delivered_at`` back to NULL for exactly ``monitor_ids``, the
    failure-path mirror of ``_claim_delivered``.

    Narrowed to this delivery's own ids, same as the claim it undoes, so a
    monitor another delivery has since claimed in the meantime is left
    alone. Caller commits.
    """
    db.execute(
        update(AgentMonitor)
        .where(AgentMonitor.id.in_(monitor_ids))
        .values(delivered_at=None)
    )


def _unclaim(
    monitor_ids: list[uuid.UUID], message_ids: list[uuid.UUID] | None = None
) -> None:
    """Un-claim ``monitor_ids`` from a fresh session, run in a thread, one
    transaction so a tick between calls never observes a half state.

    ``start_resume_turn`` makes this call after ``turns.start`` itself fails,
    the one failure mode ``_prepare_delivery`` cannot absorb on its own since
    it already returned by then. ``message_ids`` (the event and assistant
    rows ``_prepare_delivery`` committed) are deleted in the same transaction
    as the ``delivered_at`` reset: leaving that pair behind, or merely
    interrupting the assistant row, would have a retry re-claim and then
    append a second, duplicate pair on top of it.
    """
    with new_session() as db:
        _reset_delivered(db, monitor_ids)
        if message_ids:
            db.execute(delete(AgentMessage).where(AgentMessage.id.in_(message_ids)))
        db.commit()


def _prepare_delivery(delivery: Delivery) -> _Prepared | None:
    """Build the event message and turn-start kwargs for one delivery, run in
    a thread.

    Returns None when the session was deleted in the window between claiming
    and this call, when a streaming row already occupies it (a user message
    opened its own turn in that same window), or when building the turn's
    context fails after the event/assistant pair already committed; the
    latter two un-claim first (deleting the pair too, in the last case) so
    the outcome is redelivered clean on the next tick instead of lost or
    duplicated. A failure before that commit propagates instead, for
    ``start_resume_turn``'s own catch to un-claim with no pair to clean up.
    """
    with new_session() as db:
        session = db.get(AgentSession, delivery.session_id)
        if session is None:
            return None
        if any(m.status == "streaming" for m in session.messages):
            _reset_delivered(db, delivery.monitor_ids)
            db.commit()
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
        user_message = AgentMessage(
            session_id=session.id,
            role="event",
            parts={"version": 1, "parts": parts},
        )
        assistant_message = AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
        db.add_all([user_message, assistant_message])
        session.updated_at = utcnow()
        db.commit()
        db.refresh(session)
        event_message_id = user_message.id
        assistant_message_id = assistant_message.id

        try:
            history = build_history(session)
            # After the event message is written, so the still-claimed
            # monitors (already stamped delivered by claim_deliveries) never
            # resurface as notes here, only what settled since carries one.
            # Its own claims on those other monitors commit inline, so a
            # failure here leaves them pending, not part of this delivery's
            # cleanup below.
            monitors = monitor_context(db, session)
            project = session.project
            block = subagent_block(db, session)
        except Exception:
            logger.warning(
                "Delivery context build failed for session %s, deleting its"
                " event pair and un-claiming",
                delivery.session_id,
                exc_info=True,
            )
            # Discard first: monitor_context claims settled monitors as it
            # goes and only commits once it finishes building every note, so
            # a raise partway through leaves those UPDATEs pending in this
            # same session, on monitors that are no part of this delivery.
            # Committing them alongside our own cleanup below would claim
            # them without ever delivering their outcome.
            db.rollback()
            db.execute(
                delete(AgentMessage).where(
                    AgentMessage.id.in_([event_message_id, assistant_message_id])
                )
            )
            _reset_delivered(db, delivery.monitor_ids)
            db.commit()
            return None

        kwargs: dict[str, Any] = {
            "session_id": session.id,
            "message_id": assistant_message_id,
            "user_id": session.user_id,
            "history": history,
            "prompt": text,
            "project_id": session.project_id,
            "workflow_url": project.workflow_url,
            "workdir": project_dir(project),
            "model": session.model,
            "instructions": session.instructions,
            "active_skill": session.active_skill,
            "monitors": monitors,
        }
        # A resumed subagent (depth-1+) needs its dispatch block replayed so
        # the child turn still knows which subagent it is. A consultant
        # session has none, so the key is left out rather than sent as None.
        if block is not None:
            kwargs["subagent"] = block

        return _Prepared(kwargs=kwargs, event_message_id=event_message_id)


async def start_resume_turn(delivery: Delivery, turns: TurnRegistry) -> None:
    """Carry ``delivery`` into its session on the loop, contained so it
    cannot kill reconcile.

    A ``_prepare_delivery`` failure before it ever commits needs only its
    monitors un-claimed here; one after its commit, or a ``turns.start``
    failure past that point, needs its event/assistant pair deleted too, so
    a retry never finds a stale pair to duplicate on top of.
    """
    try:
        prepared = await asyncio.to_thread(_prepare_delivery, delivery)
    except Exception:
        logger.warning(
            "Delivery preparation failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        await asyncio.to_thread(_unclaim, delivery.monitor_ids)
        return
    if prepared is None:
        return
    try:
        turns.start(**prepared.kwargs)
    except Exception:
        logger.warning(
            "Delivery turn start failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        await asyncio.to_thread(
            _unclaim,
            delivery.monitor_ids,
            [prepared.event_message_id, prepared.kwargs["message_id"]],
        )
