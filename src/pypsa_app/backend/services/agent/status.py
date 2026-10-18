"""The one writer moving an agent message off an open status.

``settle_message`` is a guarded conditional UPDATE that only wins from
``queued`` or ``streaming``, so a late writer (a turn finishing after a Stop
settled it, a second terminal path) can never rewrite a settled row. The
insert in ``turn_open.open_spec`` and ``turn_begin``'s queued-to-streaming move
are the only other status writes.

``reap_stale_turns`` is the reaper's bulk form for turns whose worker stopped
heartbeating.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

from pypsa_app.backend import jobs
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.models import AgentMessage, Job, MessageStatus, utcnow
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

OPEN_STATUSES = frozenset({MessageStatus.QUEUED, MessageStatus.STREAMING})
"""A row in one of these is not settled: queued waits for the worker, streaming runs."""
TURN_STALE_AFTER = timedelta(seconds=30)
"""A turn whose job heartbeat is older than this is interrupted."""
TURN_BACKSTOP_SLACK = timedelta(seconds=120)
"""Past the turn timeout by this much, a turn is interrupted whatever its heartbeat."""


def settle_message(
    db: Session,
    message_id: uuid.UUID,
    to: MessageStatus,
    **fields: object,
) -> bool:
    """Move an open message to ``to``, writing ``fields`` alongside.

    True when this call won. False when the row is gone or already settled,
    in which case nothing is written. Never commits.
    """
    if to in OPEN_STATUSES:
        msg = "settle_message() only moves a message to a settled status"
        raise ValueError(msg)
    result = db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.id == message_id,
            AgentMessage.status.in_(OPEN_STATUSES),
        )
        .values(status=to, completed_at=utcnow(), **fields)
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount > 0


def reap_stale_turns(db: Session) -> int:
    """Settle open turns whose worker stopped heartbeating to interrupted.

    A turn is stale once its job's heartbeat is older than ``TURN_STALE_AFTER``,
    or once its row outlives ``agent_turn_timeout`` plus ``TURN_BACKSTOP_SLACK``
    whatever its heartbeat says, which also covers a row no worker ever
    claimed. A stranded open row would otherwise make ``claim_deliveries`` skip
    that session for good. Persisted parts stay untouched and the job closes.
    Caller commits. Returns the count reaped.
    """
    backstop = db_now(
        -(timedelta(seconds=settings.agent_turn_timeout) + TURN_BACKSTOP_SLACK)
    )
    stale = set(
        db.scalars(
            select(Job.ref_id).where(
                Job.kind == "turn",
                Job.done_at.is_(None),
                Job.heartbeat_at < db_now(-TURN_STALE_AFTER),
            )
        )
    )
    stale.update(
        db.scalars(
            select(AgentMessage.id).where(
                AgentMessage.status.in_(OPEN_STATUSES),
                AgentMessage.created_at < backstop,
            )
        )
    )
    reaped = 0
    for message_id in stale:
        reaped += settle_message(db, message_id, MessageStatus.INTERRUPTED)
        jobs.mark_done(db, "turn", message_id)
    return reaped
