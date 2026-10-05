"""build_history turns session messages into the agent service's history entries."""

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent.history import build_history


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_user(db: Session) -> User:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def add_session(db: Session, user: User) -> AgentSession:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return session


def add_text_message(
    db: Session, session: AgentSession, role: str, text: str, status: str = "complete"
) -> AgentMessage:
    message = AgentMessage(
        session_id=session.id,
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
    )
    db.add(message)
    db.commit()
    return message


def add_recorded_message(
    db: Session,
    session: AgentSession,
    model_messages: list[dict[str, Any]],
    status: str = "complete",
) -> AgentMessage:
    message = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": [{"type": "text", "text": "ignored"}]},
        status=status,
        model_messages=model_messages,
    )
    db.add(message)
    db.commit()
    return message


def test_skips_user_row_before_recorded_assistant_row(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "user", "hi")
    add_recorded_message(db, session, [{"kind": "request", "parts": []}])
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [
        {"kind": "recorded", "messages": [{"kind": "request", "parts": []}]}
    ]


def test_keeps_user_text_before_errored_assistant_row(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "user", "hi")
    add_text_message(db, session, "assistant", "boom", status="error")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [{"kind": "text", "role": "user", "content": "hi"}]


def test_drops_streaming_assistant_rows(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "user", "hi")
    add_text_message(db, session, "assistant", "partial", status="streaming")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [{"kind": "text", "role": "user", "content": "hi"}]


def test_excludes_the_final_prompt_row(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "user", "only prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == []


def test_event_row_becomes_user_text(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "event", "run finished")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [{"kind": "text", "role": "user", "content": "run finished"}]


def test_complete_assistant_without_model_messages_becomes_text(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    add_text_message(db, session, "user", "hi")
    add_text_message(db, session, "assistant", "hello there")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [
        {"kind": "text", "role": "user", "content": "hi"},
        {"kind": "text", "role": "assistant", "content": "hello there"},
    ]


def test_superseded_assistant_row_never_reaches_the_model(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user)
    prompt = add_text_message(db, session, "user", "hi")
    old = add_recorded_message(db, session, [{"kind": "request", "parts": ["old"]}])
    old.prompt_id = prompt.id
    old.active = False
    new = add_recorded_message(db, session, [{"kind": "request", "parts": ["new"]}])
    new.prompt_id = prompt.id
    db.commit()
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)
    history = build_history(session)

    assert history == [
        {"kind": "recorded", "messages": [{"kind": "request", "parts": ["new"]}]}
    ]
