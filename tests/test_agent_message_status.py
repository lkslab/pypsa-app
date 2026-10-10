"""The guarded message status writer."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.liveness import as_instance, current_instance_id
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
)
from pypsa_app.backend.services.agent import turns as turns_module
from pypsa_app.backend.services.agent.status import settle_message
from tests.helpers.users import add_project, add_user


def _message(
    db: Session, status: MessageStatus, owner: uuid.UUID | None = None
) -> AgentMessage:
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
        owner_instance_id=owner,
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


def test_settle_message_refuses_streaming_as_a_target(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING)

    with pytest.raises(ValueError, match="streaming"):
        settle_message(engine_db, message.id, MessageStatus.STREAMING)


def test_settle_message_with_a_matching_owner_wins(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING, owner=uuid.uuid4())

    won = settle_message(
        engine_db,
        message.id,
        MessageStatus.COMPLETE,
        owner=message.owner_instance_id,
    )
    engine_db.commit()

    assert won is True
    engine_db.refresh(message)
    assert message.status == MessageStatus.COMPLETE


def test_settle_message_with_another_owner_writes_nothing(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING, owner=uuid.uuid4())

    won = settle_message(
        engine_db,
        message.id,
        MessageStatus.COMPLETE,
        owner=uuid.uuid4(),
        parts={"v": 1},
    )
    engine_db.commit()

    assert won is False
    engine_db.refresh(message)
    assert message.status == MessageStatus.STREAMING
    assert message.parts == {}


def test_persist_from_another_instance_is_refused(engine_db: Session) -> None:
    owner_a = uuid.uuid4()
    message = _message(engine_db, MessageStatus.STREAMING, owner=owner_a)
    spec = SimpleNamespace(message_id=message.id, session_id=message.session_id)
    acc = turns_module._PartsAccumulator()
    acc.parts.append({"type": "text", "text": "late"})

    with as_instance(uuid.uuid4()):
        assert current_instance_id() != owner_a
        turns_module._persist(spec, acc)  # type: ignore[arg-type]

    engine_db.refresh(message)
    assert message.status == MessageStatus.STREAMING
    assert message.parts == {}

    with as_instance(owner_a):
        turns_module._persist(spec, acc)  # type: ignore[arg-type]

    engine_db.refresh(message)
    assert message.status == MessageStatus.COMPLETE
