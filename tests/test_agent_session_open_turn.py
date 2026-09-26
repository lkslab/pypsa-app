"""Unit tests for `open_interactive_turn`, the sync block `post_message` runs
in a threadpool."""

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
    apply_generated_title,
    first_exchange,
)
from pypsa_app.backend.services.agent.turn_open import (
    AssistantUnavailableError,
    TurnInProgressError,
    open_interactive_turn,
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


def test_open_interactive_turn_while_a_message_streams_raises_and_adds_no_rows(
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
        open_interactive_turn(db, session, "hello")

    assert len(db.scalars(select(AgentMessage)).all()) == 1


# --- uq_agent_messages_streaming: the model-level index directly -----------


def test_streaming_index_rejects_a_second_streaming_row_in_one_session(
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

    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_streaming_index_allows_streaming_rows_in_different_sessions(
    db: Session,
) -> None:
    user = _user(db)
    session_a = _session(db, user)
    session_b = _session(db, user)

    db.add_all(
        [
            AgentMessage(
                session_id=session_a.id,
                role="assistant",
                parts={},
                status="streaming",
            ),
            AgentMessage(
                session_id=session_b.id,
                role="assistant",
                parts={},
                status="streaming",
            ),
        ]
    )
    db.commit()

    assert len(db.scalars(select(AgentMessage)).all()) == 2


def test_streaming_index_allows_a_second_non_streaming_row_in_one_session(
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

    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="complete"
        )
    )
    db.commit()

    assert len(db.scalars(select(AgentMessage)).all()) == 2


def test_open_interactive_turn_titles_session_history_ends_with_user_message(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)

    spec = open_interactive_turn(db, session, "  What is\n the peak   load?  ")

    assert session.name == "What is the peak load?"
    # The new pair's own user message is the prompt, not history: the very
    # first turn in a session has nothing to look back on yet.
    assert spec.history == []

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    spec_again = open_interactive_turn(db, session, "and now?")

    assert session.name == "What is the peak load?", "only the first message titles"
    assert spec_again.history[-1] == {
        "kind": "text",
        "role": "user",
        "content": "  What is\n the peak   load?  ",
    }


def test_open_interactive_turn_when_the_capability_is_disabled_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _user(db)
    session = _session(db, user)
    monkeypatch.setattr(settings, "agent_service_url", None)
    monkeypatch.setattr(settings, "agent_service_secret", None)

    with pytest.raises(AssistantUnavailableError):
        open_interactive_turn(db, session, "hello")

    assert len(db.scalars(select(AgentMessage)).all()) == 0


def test_first_exchange_returns_both_texts_for_a_fresh_completed_pair(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?")
    assistant_message = db.scalars(
        select(AgentMessage).where(AgentMessage.role == "assistant")
    ).one()
    assistant_message.status = "complete"
    assistant_message.parts = {
        "version": 1,
        "parts": [{"type": "text", "text": "It is 80 GW."}],
    }
    db.commit()

    exchange = first_exchange(db, session.id)

    assert exchange is not None
    assert exchange.user_text == "What is the peak load?"
    assert exchange.assistant_text == "It is 80 GW."


def test_first_exchange_returns_none_for_a_subagent_child_session(
    db: Session,
) -> None:
    user = _user(db)
    parent = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, parent, "spawn a subagent")
    parent_message = db.scalars(
        select(AgentMessage).where(AgentMessage.role == "user")
    ).one()
    child = _session(
        db, user, name=DEFAULT_SESSION_NAME, parent_message_id=parent_message.id
    )
    db.add(
        AgentMessage(
            session_id=child.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
        )
    )
    db.add(
        AgentMessage(
            session_id=child.id,
            role="assistant",
            status="complete",
            parts={"version": 1, "parts": [{"type": "text", "text": "hello"}]},
        )
    )
    db.commit()

    assert first_exchange(db, child.id) is None


def test_first_exchange_returns_none_when_the_assistant_message_errored(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "a question")
    assistant_message = db.scalars(
        select(AgentMessage).where(AgentMessage.role == "assistant")
    ).one()
    assistant_message.status = "error"
    assistant_message.parts = {
        "version": 1,
        "parts": [{"type": "text", "text": "partial"}],
    }
    db.commit()

    assert first_exchange(db, session.id) is None


def test_first_exchange_returns_none_when_the_assistant_message_has_no_text(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "a question")
    assistant_message = db.scalars(
        select(AgentMessage).where(AgentMessage.role == "assistant")
    ).one()
    assistant_message.status = "complete"
    assistant_message.parts = {
        "version": 1,
        "parts": [{"type": "tool-call", "id": "1", "name": "x", "args": {}}],
    }
    db.commit()

    assert first_exchange(db, session.id) is None


def test_first_exchange_returns_none_for_a_session_with_four_messages(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "first question")
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
        message.parts = {"version": 1, "parts": [{"type": "text", "text": "reply"}]}
    db.commit()
    open_interactive_turn(db, session, "second question")

    assert first_exchange(db, session.id) is None


def test_apply_generated_title_writes_on_a_still_default_name(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "a question"}]},
        )
    )
    db.commit()

    result = apply_generated_title(db, session.id, "A generated title")

    assert result == "A generated title"
    db.refresh(session)
    assert session.name == "A generated title"


def test_apply_generated_title_leaves_updated_at_unchanged(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?")
    prior_updated_at = session.updated_at

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result == "Peak load analysis"
    db.refresh(session)
    assert session.updated_at == prior_updated_at


def test_apply_generated_title_writes_on_the_app_derived_name(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?")
    assert session.name == "What is the peak load?"

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result == "Peak load analysis"
    db.refresh(session)
    assert session.name == "Peak load analysis"


def test_apply_generated_title_leaves_a_user_renamed_session_untouched(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?")
    session.name = "My own title"
    db.commit()

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result is None
    db.refresh(session)
    assert session.name == "My own title"


def test_apply_generated_title_returns_false_on_an_empty_title(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?")

    result = apply_generated_title(db, session.id, "   ")

    assert result is None
    db.refresh(session)
    assert session.name == "What is the peak load?"
