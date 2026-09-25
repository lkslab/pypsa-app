"""Dispatch a subagent as a child session, one turn deep.

``DEPTH_CAP``, taken from ``agent.contract``, is phase 1's own nesting bound,
read here rather than duplicated so the backend and the agent service always
agree on it. ``dispatch_subagent`` is the sync half of the back-channel dispatch route
(``routes/agent/backchannel/subagents.py``), which starts the child turn
itself since only the route has the running event loop ``TurnRegistry.start``
needs. ``subagent_block`` recovers the same input for a resumed child turn,
consumed by the resume path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from agent.contract import DEPTH_CAP
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentMessage, AgentSession, MonitorKind, utcnow
from pypsa_app.backend.services.agent.monitors import arm_monitor

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.services.agent.turn_spec import TurnSpec

# Guards subagent_depth's walk against a stray cycle in the data, well past
# DEPTH_CAP (mirrors session.py's own bound).
_MAX_DEPTH_WALK = 20


class AlreadyDispatchedError(DomainError):
    """Refused: this call id already spawned a child session from this turn."""

    status_code = 409


class SubagentDepthError(DomainError):
    """Refused: dispatching would nest a subagent past ``DEPTH_CAP``."""

    status_code = 422


@dataclass(frozen=True)
class DispatchedSubagent:
    """What the back-channel route needs to start the child turn and answer
    the dispatch call."""

    child_session_id: uuid.UUID
    child_message_id: uuid.UUID
    monitor_id: uuid.UUID
    depth: int
    model: str | None
    spec: TurnSpec


def subagent_depth(db: Session, session: AgentSession) -> int:
    """How many dispatch calls nest above ``session``, 0 for a consultant
    session with no parent.

    Walks ``parent_message_id -> AgentMessage.session -> ...`` one generation
    at a time, bounded by ``_MAX_DEPTH_WALK`` against a stray cycle in the
    data since ``DEPTH_CAP`` already caps any real nesting.
    """
    depth = 0
    current = session
    while current.parent_message_id is not None and depth < _MAX_DEPTH_WALK:
        parent_message = db.get(AgentMessage, current.parent_message_id)
        if parent_message is None:
            break
        current = parent_message.session
        depth += 1
    return depth


def _find_duplicate(
    db: Session, *, parent_message_id: uuid.UUID, call_id: str
) -> AgentSession | None:
    return db.scalar(
        select(AgentSession).where(
            AgentSession.parent_message_id == parent_message_id,
            AgentSession.dispatch_call_id == call_id,
        )
    )


def dispatch_subagent(
    db: Session,
    *,
    turn: AgentMessage,
    user: User,
    project: Project,
    name: str,
    input_data: dict[str, Any],
    call_id: str | None,
) -> DispatchedSubagent:
    """Spawn ``name``'s child session off ``turn``, arm the watch on the
    dispatching session, and hand back what starts the child's own turn.

    Checks the depth cap first (refuses past ``DEPTH_CAP`` deep), then a
    duplicate ``call_id`` from the same turn (the model retrying a dispatch
    call it already made). The child session inherits the parent's model,
    since a subagent's own model is not independently configurable. Nothing
    here validates ``name`` against the agent-side registry, an unknown name
    settles through the child turn's own refusal, keeping the backend
    agnostic of the subagent registry. One transaction throughout: the child
    session's own flush, the opening core's flush, and ``arm_monitor``'s
    commit, so a failure anywhere before that commit leaves no child session
    behind.
    """
    # Local import: turn_open's own import chain imports this module (for
    # subagent_block, which the core needs to build every spec), so a
    # module-level import here would cycle.
    from pypsa_app.backend.services.agent.turn_open import open_spec  # noqa: PLC0415

    depth = subagent_depth(db, turn.session) + 1
    if depth > DEPTH_CAP:
        msg = f"subagent depth cap of {DEPTH_CAP} exceeded"
        raise SubagentDepthError(msg)
    if call_id is not None:
        duplicate = _find_duplicate(db, parent_message_id=turn.id, call_id=call_id)
        if duplicate is not None:
            msg = "already dispatched"
            raise AlreadyDispatchedError(msg)

    child = AgentSession(
        user_id=user.id,
        project_id=project.id,
        name=name,
        model=turn.session.model,
        subagent_name=name,
        parent_message_id=turn.id,
        dispatch_call_id=call_id,
    )
    db.add(child)
    db.flush()

    event_row = AgentMessage(
        session_id=child.id,
        role="event",
        status="complete",
        parts={
            "version": 1,
            "parts": [{"type": "subagent-input", "input": input_data}],
        },
    )
    spec = open_spec(db, child, event_row, prompt="")

    monitor = arm_monitor(
        db,
        session=turn.session,
        kind=MonitorKind.SUBAGENT,
        subject_id=spec.message_id,
        name=name,
        message=f"Watching subagent {name}.",
    )

    return DispatchedSubagent(
        child_session_id=child.id,
        child_message_id=spec.message_id,
        monitor_id=monitor.id,
        depth=depth,
        model=child.model,
        spec=spec,
    )


def settle_dispatch_failure(db: Session, child_message_id: uuid.UUID) -> None:
    """Settle a freshly dispatched child's assistant row to ``interrupted``
    after ``turns.start`` itself raised.

    ``dispatch_subagent`` has already committed the child session, its
    streaming assistant row and the parent's armed monitor by the time the
    back-channel route calls ``turns.start``; left streaming, the child would
    only settle at the monitor's own expiry. Interrupting it here lets
    ``_apply_subagent_decision`` fire the parent's watch on the next
    reconcile tick instead.
    """
    message = db.get(AgentMessage, child_message_id)
    if message is not None:
        message.status = "interrupted"
        message.completed_at = utcnow()
        db.commit()


def subagent_block(db: Session, session: AgentSession) -> dict[str, Any] | None:
    """The child turn's own ``subagent`` payload block, recovered from its
    opening event message. ``None`` for a consultant session (no dispatch
    ever spawned it).

    ``dispatch_subagent`` always writes the ``subagent-input`` part on a
    subagent session's opening event message, so its absence is a data error,
    not a shape the caller should quietly paper over with an empty input —
    raises instead. Not client-driven (only the resume path calls this), so a
    plain error is enough; ``resume._prepare_delivery`` already treats any
    raise here as a failed delivery to un-claim and retry.
    """
    if session.subagent_name is None:
        return None
    opening = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session.id, AgentMessage.role == "event")
        .order_by(AgentMessage.created_at)
    ).first()
    input_data: dict[str, Any] | None = None
    if opening is not None and isinstance(opening.parts, dict):
        for part in opening.parts.get("parts", []):
            if isinstance(part, dict) and part.get("type") == "subagent-input":
                input_data = part.get("input", {})
                break
    if input_data is None:
        msg = f"subagent session {session.id} has no opening subagent-input part"
        raise ValueError(msg)
    return {
        "name": session.subagent_name,
        "input": input_data,
        "call_id": session.dispatch_call_id,
        "depth": subagent_depth(db, session),
    }


__all__ = [
    "AlreadyDispatchedError",
    "DispatchedSubagent",
    "SubagentDepthError",
    "dispatch_subagent",
    "settle_dispatch_failure",
    "subagent_block",
    "subagent_depth",
]
