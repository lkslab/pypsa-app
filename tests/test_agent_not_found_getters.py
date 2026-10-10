"""Not-found paths of the getters the agent routes delegate to."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import AgentSession, User
from pypsa_app.backend.services.agent.session import (
    get_own_session,
    get_session_for_admin,
    get_session_message,
)


def test_not_found_error_is_a_404_with_the_wire_shape() -> None:
    err = NotFoundError("Thing not found")
    assert err.status_code == 404
    assert err.body() == {"detail": "Thing not found"}


def test_get_own_session_unknown_id(engine_db: Session) -> None:
    user = User(username="nf-user", email="nf@example.com")
    with pytest.raises(NotFoundError, match="Session not found"):
        get_own_session(engine_db, user, uuid.uuid4())


def test_get_session_for_admin_unknown_id(engine_db: Session) -> None:
    with pytest.raises(NotFoundError, match="Session not found"):
        get_session_for_admin(engine_db, uuid.uuid4())


def test_get_session_message_unknown_id(engine_db: Session) -> None:
    session = AgentSession(id=uuid.uuid4())
    with pytest.raises(NotFoundError, match="Message not found"):
        get_session_message(engine_db, session, uuid.uuid4())
