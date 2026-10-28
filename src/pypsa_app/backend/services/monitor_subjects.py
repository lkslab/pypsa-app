"""The read other service domains use to mark monitored subjects, by subject id.

Imports only ``models`` and ``sqlalchemy``, never ``monitors``, so ``runs`` and
``tasks`` can mark monitored rows without reaching the monitor state machine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorState,
    User,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session


def armed_subject_ids(
    db: Session, *, user: User, subject_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """The subset of ``subject_ids`` an ARMED monitor on one of ``user``'s own
    sessions watches, for marking rows a listing shows as monitored.

    One indexed join from ``AgentMonitor`` to ``AgentSession`` scoped to the
    user, no query at all when ``subject_ids`` is empty.
    """
    if not subject_ids:
        return set()
    rows = db.scalars(
        select(AgentMonitor.subject_id)
        .join(AgentSession, AgentSession.id == AgentMonitor.session_id)
        .where(
            AgentSession.user_id == user.id,
            AgentMonitor.state == MonitorState.ARMED,
            AgentMonitor.subject_id.in_(subject_ids),
        )
    ).all()
    return set(rows)
