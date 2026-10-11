"""The one writer moving an agent message off ``streaming``.

``settle_message`` is a guarded conditional UPDATE that only wins from
``streaming``, so a late writer (a turn finishing after a Stop settled it, a
second terminal path) can never rewrite a settled row. The streaming insert
in ``turn_open.open_spec`` is the only other status write.

``reap_stale_turns`` is the reaper's bulk form for turns whose agent stopped
pushing.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import or_, update

from pypsa_app.backend.claims import db_now
from pypsa_app.backend.models import AgentMessage, MessageStatus, utcnow
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

TURN_STALE_AFTER = timedelta(seconds=30)
"""A streaming turn whose last push is older than this is interrupted."""
TURN_BACKSTOP_SLACK = timedelta(seconds=120)
"""Past the turn timeout by this much, a turn is interrupted whatever its heartbeat."""


def settle_message(
    db: Session,
    message_id: uuid.UUID,
    to: MessageStatus,
    **fields: object,
) -> bool:
    """Move a streaming message to ``to``, writing ``fields`` alongside.

    True when this call won. False when the row is gone or already settled,
    in which case nothing is written. Never commits.
    """
    if to is MessageStatus.STREAMING:
        msg = "settle_message() never moves a message to streaming"
        raise ValueError(msg)
    result = db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.id == message_id,
            AgentMessage.status == MessageStatus.STREAMING,
        )
        .values(status=to, completed_at=utcnow(), **fields)
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount > 0


def reap_stale_turns(db: Session) -> int:
    """Settle streaming messages whose agent stopped pushing to interrupted.

    A turn is stale once its heartbeat is older than ``TURN_STALE_AFTER``, or
    once it outlives ``agent_turn_timeout`` plus ``TURN_BACKSTOP_SLACK``
    whatever its heartbeat says. A stranded streaming row would otherwise make
    ``claim_deliveries`` skip that session for good. Persisted parts stay
    untouched. Caller commits. Returns the count reaped.
    """
    result = db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.status == MessageStatus.STREAMING,
            or_(
                AgentMessage.heartbeat_at < db_now(-TURN_STALE_AFTER),
                AgentMessage.created_at
                < db_now(
                    -(
                        timedelta(seconds=settings.agent_turn_timeout)
                        + TURN_BACKSTOP_SLACK
                    )
                ),
            ),
        )
        .values(status=MessageStatus.INTERRUPTED, completed_at=db_now())
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount
