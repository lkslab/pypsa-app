"""The narrow read/revoke surface other service domains use on monitors, by
subject id.

Imports only ``models`` and ``sqlalchemy``, never ``monitors``, so ``runs`` can
mark and revoke monitors without reaching the 900-line state machine.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorState,
    User,
    utcnow,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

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


def clear_subject_monitors(db: Session, subject_id: uuid.UUID) -> int:
    """Settle every ARMED monitor on ``subject_id``, across all sessions, to
    CLEARED with a REVOKED outcome, for the task-cancel path.

    Does not commit, the caller (``cancel_task``) commits once alongside its
    own cancellation write.
    """
    monitors = db.scalars(
        select(AgentMonitor).where(
            AgentMonitor.subject_id == subject_id,
            AgentMonitor.state == MonitorState.ARMED,
        )
    ).all()
    now = utcnow()
    for monitor in monitors:
        clear_monitor(monitor, {"state": "REVOKED"}, now)
    return len(monitors)


def json_safe(outcome: dict[str, Any]) -> dict[str, Any]:
    """Coerce ``outcome`` to plain JSON before it reaches the JSON column.

    A task-kind outcome carries a flow's persisted ``TaskResult`` almost
    verbatim (``_decide_task_monitor``), so a value that slipped past that
    boundary as something other than plain JSON (a stray ``UUID``, say)
    would otherwise only surface as a crash at commit time here, taking the
    whole ``evaluate_monitors`` batch down with it. ``default=str`` is the
    same fallback ``_task_success_text`` already applies to a task's result.
    """
    return cast("dict[str, Any]", json.loads(json.dumps(outcome, default=str)))


def clear_monitor(
    monitor: AgentMonitor, outcome: dict[str, Any], now: datetime
) -> None:
    monitor.state = MonitorState.CLEARED
    monitor.outcome = json_safe(outcome)
    monitor.settled_at = now
