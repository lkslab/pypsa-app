"""Unit tests for `open_interactive_turn`, the sync block `post_message` runs
in a threadpool."""

import uuid

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Job,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    TitleSource,
    User,
)
from pypsa_app.backend.schemas.agent import AgentMessageCreate
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent import session as session_service
from pypsa_app.backend.services.agent.session import apply_generated_title
from pypsa_app.backend.services.agent.skills import close_study
from pypsa_app.backend.services.agent.turn_open import (
    AssistantUnavailableError,
    TurnInProgressError,
    open_interactive_turn,
)
from tests.helpers.agent import (
    open_interactive,
    open_regenerate,
    seed_first_exchange_session,
)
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


@pytest.mark.parametrize("status", ["queued", "streaming"])
def test_open_interactive_turn_while_a_message_is_open_raises_and_adds_no_rows(
    db: Session, status: str
) -> None:
    user = _user(db)
    session = _session(db, user)
    db.add(
        AgentMessage(session_id=session.id, role="assistant", parts={}, status=status)
    )
    db.commit()

    with pytest.raises(TurnInProgressError):
        open_interactive_turn(db, session, "hello", uuid.uuid4(), skill="study")

    assert len(db.scalars(select(AgentMessage)).all()) == 1
    db.refresh(session)
    assert not session.skills
    assert not session.invoked_skills


# --- uq_agent_messages_streaming: the model-level index directly -----------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("streaming", "streaming"),
        ("queued", "queued"),
        ("queued", "streaming"),
        ("streaming", "queued"),
    ],
)
def test_streaming_index_rejects_a_second_open_row_in_one_session(
    db: Session, first: str, second: str
) -> None:
    user = _user(db)
    session = _session(db, user)
    db.add(
        AgentMessage(session_id=session.id, role="assistant", parts={}, status=first)
    )
    db.commit()

    db.add(
        AgentMessage(session_id=session.id, role="assistant", parts={}, status=second)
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


def test_open_interactive_turn_queues_the_reply_with_its_turn_job(db: Session) -> None:
    session = _session(db, _user(db))
    message_id = uuid.uuid4()

    open_interactive_turn(db, session, "hello", message_id)

    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    assert reply.status == "queued"
    job = db.scalars(select(Job).where(Job.kind == "turn")).one()
    assert (job.ref_id, job.group_key, job.done_at) == (
        message_id,
        f"session:{session.id}",
        None,
    )


def test_open_interactive_turn_titles_session_history_ends_with_user_message(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)

    spec = open_interactive(db, session, "  What is\n the peak   load?  ")

    assert session.name == "What is the peak load?"
    # The new pair's own user message is the prompt, not history: the very
    # first turn in a session has nothing to look back on yet.
    assert spec.history == []

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    spec_again = open_interactive(db, session, "and now?")

    assert session.name == "What is the peak load?", "only the first message titles"
    assert spec_again.history[-1] == {
        "kind": "text",
        "role": "user",
        "content": "  What is\n the peak   load?  ",
    }


def test_open_interactive_turn_without_a_usable_model_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _user(db)
    session = _session(db, user)
    monkeypatch.setattr(llm, "allowed_models", lambda _db: [])

    with pytest.raises(AssistantUnavailableError):
        open_interactive_turn(db, session, "hello", uuid.uuid4())

    assert len(db.scalars(select(AgentMessage)).all()) == 0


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


def test_a_generated_title_stamps_its_source_and_time(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    assert session.title_source == TitleSource.DERIVED
    assert session.title_set_at is None
    before = session.updated_at

    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"

    db.refresh(session)
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    assert session.title_set_at is not None
    assert session.updated_at == before


def test_a_user_named_session_refuses_generated_titles_forever(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    session.name = "My study"
    session.title_source = TitleSource.USER
    db.commit()

    assert apply_generated_title(db, session.id, "Peak load") is None
    assert apply_generated_title(db, session.id, "Another") is None
    db.refresh(session)
    assert session.name == "My study"
    assert session.title_set_at is None


def _user_row(db: Session) -> AgentMessage:
    return db.scalars(select(AgentMessage).where(AgentMessage.role == "user")).one()


def _settle_rows(db: Session) -> None:
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()


def test_a_skill_post_loads_and_marks_the_skill_on_session_and_spec(
    db: Session,
) -> None:
    session = _session(db, _user(db))

    spec = open_interactive(db, session, "hi", skill="study")

    assert session.skills == ["study"]
    assert session.invoked_skills == ["study"]
    assert spec.skills == ("study",)
    assert spec.invoked_skills == ("study",)
    assert spec.prompt == "hi"


def test_a_later_plain_turn_still_carries_the_skill_and_its_mark(db: Session) -> None:
    session = _session(db, _user(db))
    open_interactive_turn(db, session, "hi", uuid.uuid4(), skill="study")
    _settle_rows(db)

    spec = open_interactive(db, session, "and now?")

    assert spec.skills == ("study",)
    assert spec.invoked_skills == ("study",)


def test_the_user_row_stores_the_skill_part_and_a_blank_invocation_prompts_slash(
    db: Session,
) -> None:
    session = _session(db, _user(db))

    spec = open_interactive(db, session, "  ", skill="study")

    assert spec.prompt == "/study"
    assert _user_row(db).parts["parts"] == [{"type": "skill", "name": "study"}]


def test_a_skill_with_text_stores_both_parts(db: Session) -> None:
    session = _session(db, _user(db))

    open_interactive_turn(db, session, "plan it", uuid.uuid4(), skill="study")

    assert _user_row(db).parts["parts"] == [
        {"type": "skill", "name": "study"},
        {"type": "text", "text": "plan it"},
    ]


def test_a_blank_invocation_is_history_as_slash_study(db: Session) -> None:
    session = _session(db, _user(db))
    open_interactive_turn(db, session, "", uuid.uuid4(), skill="study")
    _settle_rows(db)

    spec = open_interactive(db, session, "next")

    assert spec.history[0] == {"kind": "text", "role": "user", "content": "/study"}


def test_blank_content_without_a_skill_and_an_unknown_skill_are_refused() -> None:
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="   ")
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="hi", skill="nope")  # type: ignore[arg-type]
    assert AgentMessageCreate(content="", skill="study").skill == "study"


def test_regenerating_an_invocation_keeps_the_prompt(db: Session) -> None:
    session = _session(db, _user(db))
    open_interactive_turn(db, session, "", uuid.uuid4(), skill="study")
    _settle_rows(db)
    db.refresh(session)
    reply = next(m for m in session.messages if m.role == "assistant")

    spec = open_regenerate(db, session, reply.id)

    assert spec.prompt == "/study"
    assert spec.invoked_skills == ("study",)


def test_close_study_clears_both_lists(db: Session) -> None:
    session = _session(db, _user(db))
    open_interactive_turn(db, session, "hi", uuid.uuid4(), skill="study")
    run = Run(
        id=uuid.uuid4(),
        project_id=session.project_id,
        workflow="wf",
        kind="bundle",
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()

    close_study(db, run)
    db.commit()
    db.refresh(session)

    assert session.skills == []
    assert session.invoked_skills == []


def test_invoking_an_already_loaded_skill_only_adds_the_mark(db: Session) -> None:
    session = _session(db, _user(db), skills=["study"])

    spec = open_interactive(db, session, "hi", skill="study")

    assert session.skills == ["study"]
    assert spec.invoked_skills == ("study",)


def test_a_first_message_with_a_skill_still_titles_the_session(db: Session) -> None:
    session = _session(db, _user(db))
    open_interactive_turn(
        db, session, "Plan a German grid study", uuid.uuid4(), skill="study"
    )
    db.refresh(session)
    assert session.name != DEFAULT_SESSION_NAME
    assert session.name == "Plan a German grid study"
