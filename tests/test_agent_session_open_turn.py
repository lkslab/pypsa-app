"""Unit tests for `open_turn`, the sync block `post_message` runs in a threadpool."""

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.services.agent.session import (
    AssistantUnavailableError,
    TurnInProgressError,
    open_turn,
)
from pypsa_app.backend.settings import settings


@pytest.fixture
def app(app_factory) -> FastAPI:
    """No routers: these tests call `open_turn` directly, never over HTTP."""
    return app_factory(
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


def _user(db: Session) -> User:
    return db.scalars(select(User)).one()


def _session(db: Session, user: User, **kwargs: object) -> AgentSession:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id, **kwargs)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def test_open_turn_while_a_message_streams_raises_and_adds_no_rows(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user)
    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    db.commit()

    with pytest.raises(TurnInProgressError):
        open_turn(db, session, user, "hello")

    assert len(db.scalars(select(AgentMessage)).all()) == 1


def test_open_turn_titles_the_session_and_later_history_ends_with_a_user_message(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)

    opened = open_turn(db, session, user, "  What is\n the peak   load?  ")

    assert session.name == "What is the peak load?"
    # The new pair's own user message is the prompt, not history: the very
    # first turn in a session has nothing to look back on yet.
    assert opened.history == []

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    opened_again = open_turn(db, session, user, "and now?")

    assert session.name == "What is the peak load?", "only the first message titles"
    assert opened_again.history[-1] == {
        "kind": "text",
        "role": "user",
        "content": "  What is\n the peak   load?  ",
    }


def test_open_turn_when_the_capability_is_disabled_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _user(db)
    session = _session(db, user)
    monkeypatch.setattr(settings, "agent_service_url", None)
    monkeypatch.setattr(settings, "agent_service_secret", None)

    with pytest.raises(AssistantUnavailableError):
        open_turn(db, session, user, "hello")

    assert len(db.scalars(select(AgentMessage)).all()) == 0
