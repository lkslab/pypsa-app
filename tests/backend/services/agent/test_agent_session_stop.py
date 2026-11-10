"""Cancelling or deleting a session stops its open turn's job.

Runs over `engine_db`, so the job `UPDATE ... RETURNING` and the cascade are the
database's own.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.agent import session as session_service
from tests.support.users import add_project, add_user, admin_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User


def _session(db: Session, user: User) -> AgentSession:
    project = add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def _turn(
    db: Session,
    session: AgentSession,
    status: MessageStatus,
    *,
    job: bool = True,
    held: bool = False,
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """An assistant message in ``status``, optionally with a turn job, committed."""
    message = AgentMessage(session_id=session.id, role="assistant", status=status)
    db.add(message)
    db.flush()
    job_id = None
    if job:
        row = jobs.enqueue(db, "turn", message.id, group_key=None)
        if held:
            row.claimed_by = uuid.uuid4()
            row.lease_until = utcnow() + dt.timedelta(hours=1)
        db.flush()
        job_id = row.id
    db.commit()
    return message.id, job_id


def _job(db: Session, job_id: uuid.UUID) -> Job:
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None
    return job


def _status(db: Session, message_id: uuid.UUID) -> MessageStatus | None:
    db.expire_all()
    return db.scalar(select(AgentMessage.status).where(AgentMessage.id == message_id))


def test_cancel_closes_an_unheld_job_and_settles_the_message(
    engine_db: Session,
) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    message_id, job_id = _turn(db, session, MessageStatus.QUEUED)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is True
    assert settled == [message_id]
    assert _status(db, message_id) == MessageStatus.CANCELLED
    assert _job(db, job_id).done_at is not None


def test_cancel_flags_a_held_job_and_leaves_it_to_the_worker(
    engine_db: Session,
) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    message_id, job_id = _turn(db, session, MessageStatus.STREAMING, held=True)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is True
    assert settled == []
    job = _job(db, job_id)
    assert job.cancel_requested is True
    assert job.done_at is None
    assert _status(db, message_id) == MessageStatus.STREAMING


def test_cancel_without_an_open_turn_cancels_nothing(engine_db: Session) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    _turn(db, session, MessageStatus.COMPLETE, job=False)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is False
    assert settled == []


def test_delete_without_an_open_turn_removes_the_session_and_its_messages(
    engine_db: Session,
) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    session_id = session.id
    message_id, job_id = _turn(db, session, MessageStatus.COMPLETE)
    jobs.mark_done(db, "turn", message_id)
    db.commit()

    session_service.delete_agent_session(session, db)

    db.expire_all()
    assert db.get(AgentSession, session_id) is None
    assert _status(db, message_id) is None
    assert _job(db, job_id).cancel_requested is False


def test_delete_flags_a_held_turn_job(engine_db: Session) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    session_id = session.id
    _, job_id = _turn(db, session, MessageStatus.STREAMING, held=True)

    session_service.delete_agent_session(session, db)

    job = _job(db, job_id)
    assert job.cancel_requested is True
    assert job.done_at is None
    assert db.get(AgentSession, session_id) is None


def test_delete_closes_an_unheld_turn_job(engine_db: Session) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    _, job_id = _turn(db, session, MessageStatus.QUEUED)

    session_service.delete_agent_session(session, db)

    assert _job(db, job_id).done_at is not None


def test_admin_delete_flags_a_held_turn_job(engine_db: Session) -> None:
    db = engine_db
    session = _session(db, add_user(db))
    session_id = session.id
    _, job_id = _turn(db, session, MessageStatus.STREAMING, held=True)

    session_service.admin_delete_session(db, admin_user(db), session)

    job = _job(db, job_id)
    assert job.cancel_requested is True
    assert job.done_at is None
    assert db.get(AgentSession, session_id) is None
