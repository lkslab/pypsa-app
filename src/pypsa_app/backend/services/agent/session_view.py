"""Session and message responses: the ORM rows plus what only a query knows."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.agent import (
    AgentArtifactCheckResponse,
    AgentMessageResponse,
    AgentSessionResponse,
    ToolCallDetail,
)
from pypsa_app.backend.services.agent.artifacts import check_artifacts
from pypsa_app.backend.services.agent.bundle import oracle_run_ids
from pypsa_app.backend.services.agent.feedback import ratings_for_session
from pypsa_app.backend.services.agent.monitors import active_monitors
from pypsa_app.backend.services.agent.session import find_tool_call, live_message_ids
from pypsa_app.backend.services.agent.versions import active_messages, version_fields

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User
    from pypsa_app.backend.referee.verdict import Stage


def session_responses(
    db: Session, sessions: Sequence[AgentSession]
) -> list[AgentSessionResponse]:
    """Each session's full response, batched with one query per relation."""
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
    """The session's messages, each carrying the caller's own rating if any."""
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


def tool_call_detail(session: AgentSession, call_id: str) -> ToolCallDetail:
    """One stored tool call with the whole return the model read."""
    return ToolCallDetail.model_validate(find_tool_call(session, call_id))


def artifact_check(
    db: Session, session: AgentSession, stage: Stage
) -> AgentArtifactCheckResponse:
    """The specs check at `stage`, with the oracle runs' prefixes post-oracle."""
    run_prefixes = oracle_run_ids(db, session.id) if stage == "post-oracle" else []
    specs = check_artifacts(session, stage)
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefixes=run_prefixes,
        specs=specs,
        passed=not specs.failed,
    )
