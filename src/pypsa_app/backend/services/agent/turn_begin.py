"""The worker's claim of a turn: validate the row, resolve access, build the input.

``begin_turn`` settles every refusal itself, so the caller either runs the
returned ``TurnInput`` or has nothing left to do.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import update

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentMessage, MessageStatus, ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.services.agent.access import resolve_turn_access
from pypsa_app.backend.services.agent.status import OPEN_STATUSES, settle_message
from pypsa_app.backend.services.agent.turn_input import TurnInput, build_turn_input
from pypsa_app.backend.services.agent.turn_sink import interrupt_turn

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TurnRefused:
    """The turn cannot run: its row is settled ERROR and its job done."""

    detail: str


def _refuse(db: Session, message_id: uuid.UUID, detail: str) -> TurnRefused:
    settle_message(db, message_id, MessageStatus.ERROR)
    jobs.mark_done(db, "turn", message_id)
    db.commit()
    return TurnRefused(detail)


def begin_turn(message_id: uuid.UUID) -> TurnInput | TurnRefused | None:
    """Claim ``message_id``'s turn for the worker.

    None when there is nothing to run, a re-claimed STREAMING row being settled
    interrupted. A QUEUED row that cannot run settles ERROR and returns
    ``TurnRefused``, otherwise the input is built and the row then moves to
    STREAMING, in that order (see the note below), and the input returns.
    """
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        if row is None or row.status not in OPEN_STATUSES:
            jobs.mark_done(db, "turn", message_id)
            db.commit()
            return None
        if row.status == MessageStatus.STREAMING:
            interrupt_turn(db, message_id)
            db.commit()
            return None

        session = row.session
        try:
            access = resolve_turn_access(
                db, session.user_id, session.project_id, action="turn", write=True
            )
            require(access, ProjectRole.EDITOR)
        except DomainError as e:
            return _refuse(db, message_id, e.detail)

        # The input is built while the row is still QUEUED: it lists the
        # project's records from disk, which grows with the project (tens of
        # seconds at a few dozen records), and under SQLite a write already
        # issued would hold the database's one write lock for that long,
        # starving the lease renewals and the instance heartbeat until the
        # reaper read the stalled heartbeat as a dead worker and interrupted
        # this very turn. The move to STREAMING is the transaction's first
        # write, so the lock is held for the monitor claim and the commit only.
        try:
            turn = build_turn_input(db, row)
        except DomainError as e:
            db.rollback()
            return _refuse(db, message_id, e.detail)
        moved = cast(
            "CursorResult[Any]",
            db.execute(
                update(AgentMessage)
                .where(
                    AgentMessage.id == message_id,
                    AgentMessage.status == MessageStatus.QUEUED,
                )
                .values(status=MessageStatus.STREAMING)
                .execution_options(synchronize_session=False)
            ),
        )
        if not moved.rowcount:
            db.rollback()
            return None
        db.commit()
        return turn
