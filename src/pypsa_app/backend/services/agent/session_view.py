"""Session and message responses: the ORM rows plus what only a query knows."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.schemas.agent import (
    AgentMessageResponse,
    AgentSessionSummary,
    AgentSessionView,
)
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.session_events import MessageFrame, SessionFrame
from pypsa_app.backend.services.agent.feedback import ratings_for_session
from pypsa_app.backend.services.agent.monitors import active_monitors
from pypsa_app.backend.services.agent.versions import active_messages, version_fields
from pypsa_app.backend.services.metering import message_costs, prices, session_cost

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User
    from pypsa_app.backend.services.agent.session_log import SessionLog


def session_summaries(sessions: Sequence[AgentSession]) -> list[AgentSessionSummary]:
    """The sessions as a listing shows them."""
    return [AgentSessionSummary.model_validate(s) for s in sessions]


def _total_tokens(db: Session, session_id: uuid.UUID) -> int | None:
    """Input plus output tokens over all the session's messages."""
    total = db.scalar(
        select(
            func.sum(
                func.coalesce(AgentMessage.input_tokens, 0)
                + func.coalesce(AgentMessage.output_tokens, 0)
            )
        ).where(
            AgentMessage.session_id == session_id,
            AgentMessage.input_tokens.is_not(None)
            | AgentMessage.output_tokens.is_not(None),
        )
    )
    return None if total is None else int(total)


def _view_fields(db: Session, user: User, session: AgentSession) -> dict[str, Any]:
    db.refresh(session)
    return {
        "id": session.id,
        "project_id": session.project_id,
        "parent_session_id": session.parent_session_id,
        "parent_message_id": session.parent_message_id,
        "name": session.name,
        "model": session.model,
        "skills": session.skills,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "monitors": active_monitors(db, [session.id]).get(session.id, []),
        "messages": message_responses(db, user, session),
        "total_tokens": _total_tokens(db, session.id),
        "cost": CostBlock.model_validate(asdict(session_cost(db, session.id))),
    }


async def session_view(
    log: SessionLog, db: Session, user: User, session: AgentSession
) -> AgentSessionView:
    """One session in full. The log head is read before the rows, and the session
    row is refreshed with them, so every frame at or below ``seq`` is already in
    the view; later ones may repeat, idempotently."""
    seq = await log.head(session.id)
    fields = await run_in_threadpool(_view_fields, db, user, session)
    return AgentSessionView(**fields, seq=seq)


def message_responses(
    db: Session, user: User, session: AgentSession
) -> list[AgentMessageResponse]:
    """The session's messages, each carrying the caller's own rating if any."""
    ratings = ratings_for_session(db, user, session.id)
    versions = version_fields(session)
    rows = active_messages(session)
    costs = message_costs(db, [m.id for m in rows]) if prices.any_priced() else {}
    responses = []
    for message in rows:
        response = AgentMessageResponse.model_validate(message)
        response.cost = costs.get(message.id)
        response.rating = ratings.get(message.id)
        if message.id in versions:
            response.version_index, response.version_count = versions[message.id]
        responses.append(response)
    return responses


def message_frame(db: Session, row: AgentMessage) -> MessageFrame:
    """The row as a ``message`` frame: unrated, with its version fields and cost."""
    response = AgentMessageResponse.model_validate(row)
    if prices.any_priced():
        response.cost = message_costs(db, [row.id]).get(row.id)
    versions = version_fields(row.session)
    if row.id in versions:
        response.version_index, response.version_count = versions[row.id]
    return MessageFrame(message=response)


def session_frame(session: AgentSession) -> SessionFrame:
    """The session's own fields as a ``session`` frame."""
    return SessionFrame.model_validate(session, from_attributes=True)
