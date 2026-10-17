"""Session and message responses: the ORM rows plus what only a query knows."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.agent import AgentMessageResponse, AgentSessionResponse
from pypsa_app.backend.services.agent.feedback import ratings_for_session
from pypsa_app.backend.services.agent.monitors import active_monitors
from pypsa_app.backend.services.agent.session import live_message_ids
from pypsa_app.backend.services.agent.versions import active_messages, version_fields

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User


def session_responses(
    db: Session, sessions: Sequence[AgentSession]
) -> list[AgentSessionResponse]:
    """Each session's full response, with its armed or pending monitors and its
    live message if any, from one query each for the whole batch."""
    session_ids = [s.id for s in sessions]
    monitors_by_session = active_monitors(db, session_ids)
    live_ids = live_message_ids(db, session_ids)
    responses = []
    for session in sessions:
        response = AgentSessionResponse.model_validate(session)
        response.monitors = monitors_by_session.get(session.id, [])
        response.live_message_id = live_ids.get(session.id)
        responses.append(response)
    return responses


def session_response(db: Session, session: AgentSession) -> AgentSessionResponse:
    """One session's full response."""
    return session_responses(db, [session])[0]


def message_responses(
    db: Session, user: User, session: AgentSession
) -> list[AgentMessageResponse]:
    """The session's messages, each carrying the caller's own rating if any.

    In local mode ``ratings_for_session`` returns an empty dict (no
    ``Feedback`` row can exist there), so no mode branch is needed.
    """
    ratings = ratings_for_session(db, user, session.id)
    versions = version_fields(session)
    responses = []
    for message in active_messages(session):
        response = AgentMessageResponse.model_validate(message)
        response.rating = ratings.get(message.id)
        if message.id in versions:
            response.version_index, response.version_count = versions[message.id]
        responses.append(response)
    return responses
