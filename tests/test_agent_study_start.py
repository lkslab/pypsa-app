"""The consultant's first turn, opened on the hand-off row a study switch left."""

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.services.agent.session import (
    study_opened_note,
    transition_skill,
)
from pypsa_app.backend.services.agent.study_start import prepare_study_turn
from tests.helpers.users import add_user


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def _answered_session(db: Session) -> tuple[AgentSession, AgentMessage]:
    """A user message and Bob's answered turn, the one that opens the study."""
    user = add_user(db)
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "yes"}]},
        )
    )
    finished = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": [{"type": "text", "text": "Starting."}]},
        status="complete",
    )
    db.add(finished)
    db.commit()
    return session, finished


def test_a_study_opened_mid_turn_opens_the_consultants_turn(db: Session) -> None:
    session, finished = _answered_session(db)
    transition_skill(db, session, "study", in_turn=True)

    spec = prepare_study_turn(session.id, finished.id, None)

    assert spec is not None
    assert spec.active_skill == "study"
    assert spec.prompt == study_opened_note(None)
    db.expire_all()
    roles = [(m.role, m.status) for m in db.get(AgentSession, session.id).messages]
    # The hand-off row is the prompt: no second event row, one streaming turn.
    assert roles == [
        ("user", "complete"),
        ("assistant", "complete"),
        ("event", "complete"),
        ("assistant", "streaming"),
    ]


def test_the_playgrounds_handover_row_is_the_prompt(db: Session) -> None:
    session, finished = _answered_session(db)
    session.active_skill = "playground"
    db.commit()
    transition_skill(db, session, "study", in_turn=True)

    spec = prepare_study_turn(session.id, finished.id, None)

    assert spec is not None
    assert spec.prompt.startswith("Playground closed")
    db.expire_all()
    events = [m for m in db.get(AgentSession, session.id).messages if m.role == "event"]
    assert len(events) == 1


def test_a_study_from_the_composer_opens_nothing(db: Session) -> None:
    """/study writes no hand-off row: the user's next message runs it."""
    session, finished = _answered_session(db)
    transition_skill(db, session, "study")

    assert prepare_study_turn(session.id, finished.id, None) is None


def test_a_session_outside_the_study_opens_nothing(db: Session) -> None:
    session, finished = _answered_session(db)

    assert prepare_study_turn(session.id, finished.id, None) is None


def test_a_running_turn_blocks_the_opening(db: Session) -> None:
    session, finished = _answered_session(db)
    transition_skill(db, session, "study", in_turn=True)
    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    db.commit()

    assert prepare_study_turn(session.id, finished.id, None) is None


def test_a_turn_already_in_the_study_opens_nothing(db: Session) -> None:
    """The consultant's own turns never open another one."""
    session, finished = _answered_session(db)
    transition_skill(db, session, "study", in_turn=True)

    assert prepare_study_turn(session.id, finished.id, "study") is None
