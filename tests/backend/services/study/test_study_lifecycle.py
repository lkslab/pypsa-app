"""The study row's lifecycle: opened by the skill load, closed on a result run."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, select

from pypsa_app.backend.models import AgentSession, Study, StudyRun, utcnow
from pypsa_app.backend.services.agent.skills import invoke_skill, record_loads
from pypsa_app.backend.services.study.lifecycle import (
    latest_study_of,
    mark_closed,
    open_study,
    open_study_of,
    prior_run_ids,
)
from tests.helpers.study import study_run
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory):
    return app_factory()


def _session(db: Session) -> AgentSession:
    user = add_user(db)
    session = AgentSession(user_id=user.id, project_id=add_project(db, user).id)
    db.add(session)
    db.commit()
    return session


def _count(db: Session, session: AgentSession) -> int:
    return db.scalar(
        select(func.count()).select_from(Study).where(Study.session_id == session.id)
    )


def _load_study_parts() -> list[dict[str, Any]]:
    return [
        {
            "type": "tool-call",
            "name": "load_skill",
            "args": {"skill": "study"},
            "summary": "{}",
        }
    ]


def test_open_study_creates_the_row_once_and_returns_it_after(db: Session) -> None:
    session = _session(db)

    first = open_study(db, session)
    second = open_study(db, session)

    assert second is first
    assert first.session_id == session.id
    assert first.project_id == session.project_id
    assert first.closed_at is None
    assert first.specs == {}
    assert first.bundle is None
    assert _count(db, session) == 1
    assert open_study_of(db, session.id) is first


def test_no_study_reads_as_none(db: Session) -> None:
    session = _session(db)

    assert open_study_of(db, session.id) is None
    assert latest_study_of(db, session.id) is None


def test_a_closed_study_is_history_and_a_new_open_row_follows(db: Session) -> None:
    session = _session(db)
    old = open_study(db, session)
    run_id = uuid.uuid4()

    mark_closed(db, old, run_id)

    assert old.closed_at is not None
    assert old.result_run_id == run_id
    assert open_study_of(db, session.id) is None
    assert latest_study_of(db, session.id) is old

    fresh = open_study(db, session)
    fresh.created_at = old.created_at + timedelta(seconds=1)
    db.flush()

    assert fresh.id != old.id
    assert _count(db, session) == 2
    assert open_study_of(db, session.id) is fresh
    assert latest_study_of(db, session.id) is fresh


def test_studies_of_other_sessions_stay_apart(db: Session) -> None:
    mine, other = _session(db), _session(db)
    open_study(db, other)

    assert open_study_of(db, mine.id) is None
    assert open_study(db, mine).session_id == mine.id


def test_prior_run_ids_follow_submission_order(db: Session) -> None:
    session = _session(db)
    study = open_study(db, session)
    db.commit()
    runs = [study_run(db, study=study) for _ in range(3)]
    now = utcnow()
    # Submitted in reverse of the insertion order.
    for offset, run in zip((1, 2, 3), runs, strict=True):
        row = db.get(StudyRun, run.id)
        row.submitted_at = now - timedelta(minutes=offset)
    db.commit()

    assert prior_run_ids(db, study.id) == [run.id for run in reversed(runs)]
    assert prior_run_ids(db, uuid.uuid4()) == []


def test_loading_the_study_skill_opens_a_row_in_the_same_transaction(
    db: Session,
) -> None:
    session = _session(db)

    record_loads(db, session.id, _load_study_parts(), utcnow() - timedelta(seconds=5))

    assert db.get(AgentSession, session.id).skills == ["study"]
    study = open_study_of(db, session.id)
    assert study is not None
    # Nothing committed yet: a rollback takes the skill and the row together.
    db.rollback()
    assert db.get(AgentSession, session.id).skills == []
    assert _count(db, session) == 0


def test_loading_the_skill_twice_keeps_one_open_study(db: Session) -> None:
    session = _session(db)
    started = utcnow() - timedelta(seconds=5)

    record_loads(db, session.id, _load_study_parts(), started)
    db.commit()
    record_loads(db, session.id, _load_study_parts(), started)
    db.commit()

    assert _count(db, session) == 1


def test_a_close_at_or_after_the_turn_start_leaves_the_skill_and_row_alone(
    db: Session,
) -> None:
    session = _session(db)
    study = open_study(db, session)
    db.commit()
    started = utcnow()
    mark_closed(db, study, uuid.uuid4())
    db.commit()

    record_loads(db, session.id, _load_study_parts(), started)
    db.commit()

    assert db.get(AgentSession, session.id).skills == []
    assert _count(db, session) == 1
    assert open_study_of(db, session.id) is None


def test_a_load_after_an_earlier_close_starts_a_fresh_study(db: Session) -> None:
    session = _session(db)
    old = open_study(db, session)
    mark_closed(db, old, uuid.uuid4())
    db.commit()

    record_loads(db, session.id, _load_study_parts(), utcnow() + timedelta(seconds=5))
    db.commit()

    fresh = open_study_of(db, session.id)
    assert fresh is not None
    assert fresh.id != old.id
    assert db.get(AgentSession, session.id).skills == ["study"]


def test_invoking_the_study_skill_opens_a_row(db: Session) -> None:
    session = _session(db)

    invoke_skill(db, session.id, "study")
    db.commit()

    assert open_study_of(db, session.id) is not None
    assert db.get(AgentSession, session.id).invoked_skills == ["study"]


def test_invoking_another_skill_opens_no_study(db: Session) -> None:
    session = _session(db)

    invoke_skill(db, session.id, "reports")
    db.commit()

    assert _count(db, session) == 0
