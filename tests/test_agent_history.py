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


def _compacted(
    db: Session,
    session: AgentSession,
    prompt: AgentMessage,
    summary: str,
    blob: str,
    status: str = "complete",
) -> AgentMessage:
    message = add_recorded_message(db, session, [{"blob": blob}], status=status)
    message.prompt_id = prompt.id
    message.compact_summary = summary
    db.commit()
    return message


def test_history_after_a_compaction_is_summary_then_its_turn_then_later_turns(
    app: FastAPI, db: Session
) -> None:
    session = add_session(db, add_user(db))
    first = add_text_message(db, session, "user", "one")
    add_recorded_message(db, session, [{"blob": "one"}]).prompt_id = first.id
    second = add_text_message(db, session, "user", "two")
    _compacted(db, session, second, "gist", "two")
    add_text_message(db, session, "user", "three")
    add_text_message(db, session, "assistant", "three-reply")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)

    assert build_history(session) == [
        {"kind": "summary", "content": "gist"},
        {"kind": "recorded", "messages": [{"blob": "two"}]},
        {"kind": "text", "role": "user", "content": "three"},
        {"kind": "text", "role": "assistant", "content": "three-reply"},
    ]


def test_a_second_compaction_supersedes_the_first(app: FastAPI, db: Session) -> None:
    session = add_session(db, add_user(db))
    first = add_text_message(db, session, "user", "one")
    _compacted(db, session, first, "old gist", "one")
    second = add_text_message(db, session, "user", "two")
    _compacted(db, session, second, "new gist", "two")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)

    assert build_history(session) == [
        {"kind": "summary", "content": "new gist"},
        {"kind": "recorded", "messages": [{"blob": "two"}]},
    ]


def test_a_superseded_compacting_row_falls_back_to_the_older_summary(
    app: FastAPI, db: Session
) -> None:
    session = add_session(db, add_user(db))
    first = add_text_message(db, session, "user", "one")
    _compacted(db, session, first, "old gist", "one")
    second = add_text_message(db, session, "user", "two")
    stale = _compacted(db, session, second, "stale gist", "two")
    stale.active = False
    db.commit()
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)

    assert build_history(session) == [
        {"kind": "summary", "content": "old gist"},
        {"kind": "recorded", "messages": [{"blob": "one"}]},
        {"kind": "text", "role": "user", "content": "two"},
    ]


def test_an_errored_compacting_row_is_ignored(app: FastAPI, db: Session) -> None:
    session = add_session(db, add_user(db))
    prompt = add_text_message(db, session, "user", "one")
    _compacted(db, session, prompt, "gist", "one", status="error")
    add_text_message(db, session, "user", "the new prompt")

    db.refresh(session)

    assert build_history(session) == [
        {"kind": "text", "role": "user", "content": "one"}
    ]


def test_a_compacting_turn_whose_prompt_is_the_final_prompt_is_ignored(
    app: FastAPI, db: Session
) -> None:
    session = add_session(db, add_user(db))
    prompt = add_text_message(db, session, "user", "one")
    add_recorded_message(db, session, [{"blob": "one"}]).prompt_id = prompt.id
    final = add_text_message(db, session, "user", "regenerated prompt")
    _compacted(db, session, final, "gist", "regen")

    db.refresh(session)
    history = build_history(session)

    assert history[0] == {"kind": "recorded", "messages": [{"blob": "one"}]}
    assert all(entry["kind"] != "summary" for entry in history)
