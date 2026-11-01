"""The guarded message status writer."""

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
)
from pypsa_app.backend.services.agent.status import settle_message
from tests.helpers.users import add_project, add_user


def _message(db: Session, status: MessageStatus) -> AgentMessage:
    user = add_user(db)
    project: Project = add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    message = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={},
        status=status,
    )
    db.add(message)
    db.commit()
    return message


def test_settle_message_wins_from_streaming(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING)

    won = settle_message(
        engine_db, message.id, MessageStatus.COMPLETE, input_tokens=7, parts={"v": 1}
    )
    engine_db.commit()

    assert won is True
    engine_db.refresh(message)
    assert message.status == MessageStatus.COMPLETE
    assert message.completed_at is not None
    assert message.input_tokens == 7
    assert message.parts == {"v": 1}


@pytest.mark.parametrize(
    "settled",
    [
        MessageStatus.COMPLETE,
        MessageStatus.ERROR,
        MessageStatus.CANCELLED,
        MessageStatus.INTERRUPTED,
    ],
)
def test_settle_message_loses_from_a_settled_status(
    engine_db: Session, settled: MessageStatus
) -> None:
    message = _message(engine_db, settled)

    won = settle_message(
        engine_db, message.id, MessageStatus.ERROR, input_tokens=7, parts={"v": 1}
    )
    engine_db.commit()

    assert won is False
    engine_db.refresh(message)
    assert message.status == settled
    assert message.completed_at is None
    assert message.input_tokens is None
    assert message.parts == {}


@pytest.mark.parametrize("target", sorted(OPEN_STATUSES))
def test_settle_message_refuses_an_open_status_as_a_target(
    engine_db: Session, target: MessageStatus
) -> None:
    message = _message(engine_db, MessageStatus.STREAMING)

    with pytest.raises(ValueError, match="settled status"):
        settle_message(engine_db, message.id, target)


def test_settle_message_wins_from_queued(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.QUEUED)

    assert settle_message(engine_db, message.id, MessageStatus.ERROR) is True
