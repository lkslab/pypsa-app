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
from pypsa_app.backend.errors import BudgetExhaustedError, DomainError
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    MessageStatus,
    Meter,
    ProjectRole,
    User,
)
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_input import TurnInput, build_turn_input
from pypsa_app.backend.services.agent.turn_sink import interrupt_turn
from pypsa_app.backend.services.metering import admit
from pypsa_app.backend.services.networks.scan import ready_networks

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TurnRefused:
    """The turn cannot run: its row is settled ERROR and its job done."""

    detail: str
    session_id: uuid.UUID


def _refuse(
    db: Session,
    message_id: uuid.UUID,
    session_id: uuid.UUID,
    detail: str,
    kind: str = "refused",
) -> TurnRefused:
    settle_message(
        db,
        message_id,
        MessageStatus.ERROR,
        failure=MessageFailure(kind=kind, message=detail).model_dump(mode="json"),
    )
    jobs.mark_done(db, "turn", message_id)
    db.commit()
    return TurnRefused(detail, session_id)


def begin_turn(message_id: uuid.UUID) -> TurnInput | TurnRefused | None:
    """Claim ``message_id``'s turn for the worker.

    None when there is nothing to run, a re-claimed STREAMING row being settled
    interrupted. A QUEUED row that cannot run settles ERROR and returns
    ``TurnRefused``, otherwise the row moves to STREAMING and the input returns.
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
            access = resolve_access(
                db.get(User, session.user_id),
                load_project_for_access(db, session.project_id),
                not_found="Project not found",
                action="turn",
                write=True,
            )
            require(access, ProjectRole.EDITOR)
            admit(db, access.user, Meter.LLM)
        except DomainError as e:
            kind = "budget" if isinstance(e, BudgetExhaustedError) else "refused"
            return _refuse(db, message_id, session.id, e.detail, kind=kind)

        # The scan commits on its own connection, which would wait on the claim's SQLite
        # write lock.
        with new_session() as scan_db:
            networks = [
                {"path": e.path, "name": e.name}
                for e in ready_networks(scan_db, session.project)
            ]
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
        db.refresh(row)
        try:
            turn = build_turn_input(db, row, networks)
        except DomainError as e:
            db.rollback()
            return _refuse(db, message_id, session.id, e.detail)
        db.commit()
        return turn
