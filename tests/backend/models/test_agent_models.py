"""Agent session and message persistence."""

import uuid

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


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    return project


def test_agent_session_roundtrip(db: Session) -> None:
    test_user = add_user(db)
    project = add_project(db, test_user)
    session = AgentSession(
        user_id=test_user.id, name="My analysis", project_id=project.id
    )
    db.add(session)
    db.flush()

    msg = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
    )
    db.add(msg)
    db.commit()

    loaded = db.get(AgentSession, session.id)
    assert loaded is not None
    assert loaded.messages[0].role == "user"
    assert loaded.messages[0].status == "complete"


def test_delete_session_cascades_messages(db: Session) -> None:
    test_user = add_user(db)
    project = add_project(db, test_user)
    session = AgentSession(user_id=test_user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    db.add(AgentMessage(session_id=session.id, role="user", parts={}))
    db.commit()

    db.delete(db.get(AgentSession, session.id))
    db.commit()
    assert db.query(AgentMessage).count() == 0
