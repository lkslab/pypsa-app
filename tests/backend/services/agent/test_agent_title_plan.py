"""`title_plan`: which titling, if any, a turn's request carries."""

import uuid
from typing import Any

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    TitleSource,
)
from pypsa_app.backend.services.agent.titles import apply_generated_title, title_plan
from tests.helpers.agent import seed_first_exchange_session


@pytest.fixture
def app(app_factory: Any) -> Any:
    return app_factory()


def _text(text: str) -> dict[str, Any]:
    return {"version": 1, "parts": [{"type": "text", "text": text}]}


def _add_exchange(db: Session, session_id: uuid.UUID, n: int) -> None:
    db.add(AgentMessage(session_id=session_id, role="user", parts=_text(f"q{n}")))
    db.add(AgentMessage(session_id=session_id, role="assistant", parts=_text(f"a{n}")))
    db.commit()


def _plan(db: Session, session_id: uuid.UUID) -> Any:
    db.expire_all()
    session = db.get(AgentSession, session_id)
    assert session is not None
    return title_plan(db, session)


def test_a_first_exchange_gets_a_first_plan(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db, "Peak load?")
    plan = _plan(db, session.id)
    assert plan is not None
    assert (plan.kind, plan.user_text, plan.name_project) == (
        "first",
        "Peak load?",
        False,
    )


def test_the_plan_names_a_default_named_project(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db, project_name_is_default=True)
    plan = _plan(db, session.id)
    assert plan is not None
    assert plan.name_project is True


def test_a_regenerate_of_the_first_reply_is_still_a_first_exchange(
    db: Session,
) -> None:
    _, session, reply = seed_first_exchange_session(db)
    reply.status = MessageStatus.COMPLETE
    reply.active = False
    db.add(
        AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
            prompt_id=reply.prompt_id,
        )
    )
    db.commit()
    plan = _plan(db, session.id)
    assert plan is not None
    assert plan.kind == "first"


def test_a_second_exchange_is_no_first_exchange(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    _add_exchange(db, session.id, 1)
    assert _plan(db, session.id) is None


def test_a_user_named_session_gets_no_plan(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    session.name = "My study"
    session.title_source = TitleSource.USER
    db.commit()
    assert _plan(db, session.id) is None


def test_a_generated_title_session_gets_no_plan(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"
    assert _plan(db, session.id) is None
