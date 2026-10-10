"""The one writer moving an agent message off ``streaming``.

``settle_message`` is a guarded conditional UPDATE that only wins from
``streaming``, so a late writer (a turn finishing after a Stop settled it, a
second terminal path) can never rewrite a settled row. The streaming insert
in ``turn_open.open_spec`` is the only other status write.

``reap_stale_turns`` is the bulk form the reaper runs for turns whose owning
instance is gone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import update

from pypsa_app.backend.claims import db_now
from pypsa_app.backend.liveness import owner_gone
from pypsa_app.backend.models import AgentMessage, MessageStatus, utcnow

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session


def settle_message(
    db: Session,
    message_id: uuid.UUID,
    to: MessageStatus,
    *,
    owner: uuid.UUID | None = None,
    **fields: object,
) -> bool:
    """Move a streaming message to ``to``, writing ``fields`` alongside.

    True when this call won. False when the row is gone or already settled,
    in which case nothing is written. Never commits.

    With ``owner`` the write also needs the row's ``owner_instance_id`` to match,
    so an instance whose row was reaped and re-owned cannot overwrite the result.
    """
    if to is MessageStatus.STREAMING:
        msg = "settle_message() never moves a message to streaming"
        raise ValueError(msg)
    guards = [
        AgentMessage.id == message_id,
        AgentMessage.status == MessageStatus.STREAMING,
    ]
    if owner is not None:
        guards.append(AgentMessage.owner_instance_id == owner)
    result = db.execute(
        update(AgentMessage)
        .where(*guards)
        .values(status=to, completed_at=utcnow(), **fields)
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount > 0


def reap_stale_turns(db: Session) -> int:
    """Settle streaming messages whose owning instance is gone to interrupted.

    A hard process death skips a turn's persist step, stranding its row at
    streaming, and ``claim_deliveries`` then skips that session for good. A
    guarded write the caller commits; persisted parts stay untouched. Returns
    the count reaped.
    """
    result = db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.status == MessageStatus.STREAMING,
            owner_gone(AgentMessage.owner_instance_id),
        )
        .values(status=MessageStatus.INTERRUPTED, completed_at=db_now())
        .execution_options(synchronize_session=False)
    )
    return cast("CursorResult[Any]", result).rowcount
