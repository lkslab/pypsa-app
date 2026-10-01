"""The one writer moving an agent message off ``streaming``.

``settle_message`` is a guarded conditional UPDATE that only wins from
``streaming``, so a late writer (a turn finishing after a Stop settled it, a
second terminal path) can never rewrite a settled row. Mirrors the runs
``transition()`` minus its callback, since settling a message fires no side
effect. The streaming insert at turn open (``turn_open.open_spec``) is the
only other status write.

``heal_orphaned_streaming`` is the boot-time bulk form of the same guard.
Like the in-memory turn registry it relies on, it is sound only for a single
API process.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, MessageStatus, utcnow

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session


def settle_message(
    db: Session, message_id: uuid.UUID, to: MessageStatus, **fields: object
) -> bool:
    """Move a streaming message to ``to``, writing ``fields`` alongside.

    True when this call won. False when the row is gone or already settled,
    in which case nothing is written. Flushes, never commits.
    """
    if to is MessageStatus.STREAMING:
        msg = "settle_message() never moves a message to streaming"
        raise ValueError(msg)
    # Autoflush is off, so push pending changes before the UPDATE.
    db.flush()
    result = db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.id == message_id,
            AgentMessage.status == MessageStatus.STREAMING,
        )
        .values(status=to, completed_at=utcnow(), **fields)
        .execution_options(synchronize_session=False)
    )
    instance = db.identity_map.get(db.identity_key(AgentMessage, message_id))
    if instance is not None:
        db.refresh(instance)
    return cast("CursorResult[Any]", result).rowcount > 0


def heal_orphaned_streaming() -> int:
    """Settle every streaming message to interrupted, run once at startup.

    A hard process death skips a turn's persist step, stranding its row at
    streaming with its in-memory buffer gone. ``claim_deliveries`` then skips
    that session for good, since a streaming row reads as a turn still live
    in it. At startup no turn is live yet, so every streaming row is provably
    orphaned and safe to settle. Returns the count healed.

    Sound only for a single API process, with more than one worker a sibling
    may be genuinely streaming, so liveness must move off the in-memory
    buffer first.
    """
    with new_session() as db:
        result = db.execute(
            update(AgentMessage)
            .where(AgentMessage.status == MessageStatus.STREAMING)
            .values(status=MessageStatus.INTERRUPTED, completed_at=utcnow())
        )
        db.commit()
        return cast("CursorResult[Any]", result).rowcount
