"""`title_plan`: which titling, if any, a turn's request carries."""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent.retitle as retitle
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.services.agent.retitle import title_plan
from pypsa_app.backend.services.agent.session import apply_generated_title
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


def _titled_session(db: Session, answered: int) -> AgentSession:
    """A GENERATED-title session with ``answered`` completed exchanges after
    the title, plus this turn's prompt and streaming reply."""
    _, session, _ = seed_first_exchange_session(db)
    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"
    db.refresh(session)
    # Push the stamp back so rows seeded below are strictly after it.
    session.title_set_at = utcnow() - timedelta(minutes=1)
    # The seeded prompt and reply predate the title: set them aside.
    for message in session.messages:
        message.active = False
        if message.role == "assistant":
            message.status = MessageStatus.COMPLETE
    db.commit()
    for n in range(answered):
        _add_exchange(db, session.id, n)
    db.add(AgentMessage(session_id=session.id, role="user", parts=_text("now")))
    db.add(
        AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
    )
    db.commit()
    return session


def test_a_first_exchange_gets_a_first_plan(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db, "Peak load?")
    plan = _plan(db, session.id)
    assert plan is not None
    assert (plan.kind, plan.user_text, plan.name_project) == (
        "first",
        "Peak load?",
        False,
    )
    assert plan.state is None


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


def test_a_later_turn_still_plans_a_first_title_while_derived(db: Session) -> None:
    """A first turn that named nothing leaves the title derived; the next turn
    proposes again, still from the first prompt."""
    _, session, _ = seed_first_exchange_session(db, "Peak load?")
    _add_exchange(db, session.id, 1)
    plan = _plan(db, session.id)
    assert plan is not None
    assert (plan.kind, plan.user_text) == ("first", "Peak load?")


def test_a_user_named_session_gets_no_plan(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    session.name = "My study"
    session.title_source = TitleSource.USER
    db.commit()
    assert _plan(db, session.id) is None


@pytest.mark.parametrize(
    ("answered", "due"),
    [(0, False), (1, False), (2, True), (3, False), (4, False), (5, True)],
    ids=["0", "1", "2", "3", "4", "5"],
)
def test_drift_is_due_every_cadence_counting_this_turn(
    db: Session, answered: int, *, due: bool
) -> None:
    session = _titled_session(db, answered)
    plan = _plan(db, session.id)
    assert (plan is not None) is due
    if plan is not None:
        assert plan.kind == "drift"
        assert plan.user_text == "now"
        assert plan.state is not None
        assert plan.state.startswith("Title: Peak load")
        assert f"q{answered - 1}" in plan.state


def test_turns_before_the_title_do_not_count(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    for n in range(3):
        _add_exchange(db, session.id, n)
    apply_generated_title(db, session.id, "Peak load")
    assert _plan(db, session.id) is None


def test_state_is_trimmed_and_oldest_dropped(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _titled_session(db, 0)
    session.title_set_at = utcnow()
    for message in session.messages:
        message.active = False
    db.commit()
    # Two completed answers after the stamp, so this turn is the third.
    for n in range(2):
        db.add(
            AgentMessage(
                session_id=session.id, role="user", parts=_text(f"{n}" + "x" * 5000)
            )
        )
        db.add(AgentMessage(session_id=session.id, role="assistant", parts=_text("y")))
    db.commit()
    monkeypatch.setattr(retitle, "STATE_TOTAL_BUDGET", 2000)
    plan = _plan(db, session.id)
    assert plan is not None
    assert plan.state is not None
    assert len(plan.state) <= 2000
    assert "1xxx" in plan.state
    assert "0xxx" not in plan.state
    assert "x" * (retitle.STATE_MESSAGE_BUDGET + 1) not in plan.state


def test_a_window_without_a_user_message_is_never_due(db: Session) -> None:
    # A monitor-resume turn's prompt is an `event` row, which the window skips.
    session = _titled_session(db, 0)
    session.title_set_at = utcnow()
    for message in session.messages:
        message.active = False
    db.commit()
    for n in range(2):
        db.add(
            AgentMessage(
                session_id=session.id, role="event", parts=_text(f"outcome {n}")
            )
        )
        db.add(
            AgentMessage(session_id=session.id, role="assistant", parts=_text(f"a{n}"))
        )
    db.commit()
    assert _plan(db, session.id) is None
