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
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.monitors import Delivery
    from pypsa_app.backend.services.agent.turns import TurnRegistry

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    utcnow,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context, outcome_text
from pypsa_app.backend.services.project_workdir import project_dir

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
            .values(status="interrupted")
        )
        db.commit()
        return cast("CursorResult[Any]", result).rowcount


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


def _unclaim(monitor_ids: list[uuid.UUID], message_id: uuid.UUID | None = None) -> None:
    """Un-claim ``monitor_ids`` from a fresh session, run in a thread.

    The call ``start_resume_turn`` makes from the async side after either of
    its two steps fails, so a delivery that never reached a turn is
    re-claimable on the next tick instead of stuck delivered forever.
    ``message_id`` is set only for a ``turns.start`` failure: ``_prepare_delivery``
    already committed that row as "streaming" before ``turns.start`` ever ran,
    and nothing else will ever move it off that status, so it must be
    interrupted here or it reads as a turn still live in the session and
    blocks every future claim (a ``_prepare_delivery`` failure needs no such
    cleanup, it heals its own committed row itself before re-raising).
    """
    with new_session() as db:
        _reset_delivered(db, monitor_ids)
        if message_id is not None:
            db.execute(
                update(AgentMessage)
                .where(AgentMessage.id == message_id)
                .values(status="interrupted")
            )
        db.commit()


def _prepare_delivery(delivery: Delivery) -> dict[str, Any] | None:
    """Build the event message and turn-start kwargs for one delivery, run in
    a thread.

    Returns the kwargs for ``TurnRegistry.start``, or None when the session
    was deleted in the window between claiming and this call, or when a
    streaming row already occupies it (a user message opened its own turn in
    that same window); the latter case un-claims first so the outcome is
    redelivered on the next tick instead of lost.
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
        parts += [
            {"type": "run-ref", "run_id": str(monitor.subject_id), "name": monitor.name}
            for monitor in ordered
            if monitor.kind == MonitorKind.RUN
        ]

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

        try:
            history = build_history(session)
            # After the event message is written, so the still-claimed
            # monitors (already stamped delivered by claim_deliveries) never
            # resurface as notes here, only what settled since carries one.
            monitors = monitor_context(db, session)
            project = session.project
            return {
                "session_id": session.id,
                "message_id": assistant_message.id,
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
        except Exception:
            # The two messages above already committed. Left as "streaming"
            # they would read as a turn still live in the session forever, so
            # interrupt this row ourselves before the caller resets
            # delivered_at for a retry.
            assistant_message.status = "interrupted"
            db.commit()
            raise


async def start_resume_turn(delivery: Delivery, turns: TurnRegistry) -> None:
    """Carry ``delivery`` into its session on the loop, contained so it
    cannot kill reconcile.

    Either step below failing un-claims the delivery's monitors: without
    that, a fired outcome that never reached a turn would sit stamped
    delivered forever, and the assistant would never resume.
    """
    try:
        kwargs = await asyncio.to_thread(_prepare_delivery, delivery)
    except Exception:
        logger.warning(
            "Delivery preparation failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        await asyncio.to_thread(_unclaim, delivery.monitor_ids)
        return
    if kwargs is None:
        return
    try:
        turns.start(**kwargs)
    except Exception:
        logger.warning(
            "Delivery turn start failed for session %s",
            delivery.session_id,
            exc_info=True,
        )
        await asyncio.to_thread(_unclaim, delivery.monitor_ids, kwargs["message_id"])
