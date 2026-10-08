"""Unit tests for `open_interactive_turn`, the sync block `post_message` runs
in a threadpool."""

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    TitleSource,
    User,
)
from pypsa_app.backend.services.agent import session as session_service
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
from tests.helpers.agent_llm import stub_models_fetch


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """No routers: these tests call `open_turn` directly, never over HTTP.

    The endpoint is stubbed: the capability check bootstraps a default from
    the fetched list and probes it, which must not reach a live provider.
    """
    stub_models_fetch(monkeypatch, {"data": [{"id": "stub-model"}]})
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
        open_interactive_turn(db, session, "hello", uuid.uuid4())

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

    spec = open_interactive_turn(
        db, session, "  What is\n the peak   load?  ", uuid.uuid4()
    )

    assert session.name == "What is the peak load?"
    # The new pair's own user message is the prompt, not history: the very
    # first turn in a session has nothing to look back on yet.
    assert spec.history == []

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    spec_again = open_interactive_turn(db, session, "and now?", uuid.uuid4())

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
        open_interactive_turn(db, session, "hello", uuid.uuid4())

    assert len(db.scalars(select(AgentMessage)).all()) == 0


def test_first_exchange_returns_both_texts_for_a_fresh_completed_pair(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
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


def test_first_exchange_returns_none_when_the_assistant_message_errored(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "a question", uuid.uuid4())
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
    open_interactive_turn(db, session, "a question", uuid.uuid4())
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
    open_interactive_turn(db, session, "first question", uuid.uuid4())
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
        message.parts = {"version": 1, "parts": [{"type": "text", "text": "reply"}]}
    db.commit()
    open_interactive_turn(db, session, "second question", uuid.uuid4())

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
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
    prior_updated_at = session.updated_at

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result == "Peak load analysis"
    db.refresh(session)
    assert session.updated_at == prior_updated_at


def test_apply_generated_title_writes_on_the_app_derived_name(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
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
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
    session.name = "My own title"
    session.title_source = TitleSource.USER
    db.commit()

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result is None
    db.refresh(session)
    assert session.name == "My own title"


def test_apply_generated_title_loses_to_a_rename_between_read_and_write(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
    real_derive = session_service.derive_title

    def derive_then_rename(title: str) -> str:
        # Runs after the fresh read, before the UPDATE.
        with new_session() as renaming:
            row = renaming.get(AgentSession, session.id)
            row.name = "My own title"
            row.title_source = TitleSource.USER
            renaming.commit()
        return real_derive(title)

    monkeypatch.setattr(session_service, "derive_title", derive_then_rename)

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result is None
    db.expire_all()
    refreshed = db.get(AgentSession, session.id)
    assert refreshed.name == "My own title"
    assert refreshed.title_source == TitleSource.USER


def test_apply_generated_title_returns_false_on_an_empty_title(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())

    result = apply_generated_title(db, session.id, "   ")

    assert result is None
    db.refresh(session)
    assert session.name == "What is the peak load?"
