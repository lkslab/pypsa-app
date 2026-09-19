"""A subagent's own child session is read-only and hidden from the default
listing, and stopping or deleting the parent reaches into the whole tree.

Route-level behavior (refusals, listing) goes through the app test client;
the cascade itself (``descendant_sessions``, ``cancel_session_turns``,
``delete_agent_session``) is exercised directly against ORM-built child
trees, since nothing in this phase yet dispatches a subagent for real.
"""

import uuid
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, Project, User
from pypsa_app.backend.services.agent.session import (
    cancel_session_turns,
    delete_agent_session,
    descendant_sessions,
)
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.users import add_project, add_user, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (admin_router, "/admin"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database and
    turn registry, standing in for a second request hitting the same
    process."""
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    other_app.state.turns = app.state.turns
    return TestClient(other_app)


def _add_session(
    db: Session,
    user: User,
    project: Project,
    *,
    subagent_name: str | None = None,
    parent_message_id: uuid.UUID | None = None,
    dispatch_call_id: str | None = None,
) -> AgentSession:
    session = AgentSession(
        user_id=user.id,
        project_id=project.id,
        subagent_name=subagent_name,
        parent_message_id=parent_message_id,
        dispatch_call_id=dispatch_call_id,
    )
    db.add(session)
    db.flush()
    return session


def _add_message(
    db: Session, session: AgentSession, *, status: str = "complete"
) -> AgentMessage:
    message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status=status
    )
    db.add(message)
    db.flush()
    return message


def _build_tree(db: Session, user: User, project: Project):
    """parent -(parent_msg)-> child -(child_msg)-> grandchild, every session's
    own message left streaming, mirroring a live nested dispatch."""
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent, status="streaming")

    child = _add_session(
        db,
        user,
        project,
        subagent_name="fixture-a",
        parent_message_id=parent_msg.id,
        dispatch_call_id="call-a",
    )
    child_msg = _add_message(db, child, status="streaming")

    grandchild = _add_session(
        db,
        user,
        project,
        subagent_name="fixture-b",
        parent_message_id=child_msg.id,
        dispatch_call_id="call-b",
    )
    grandchild_msg = _add_message(db, grandchild, status="streaming")

    db.commit()
    return parent, parent_msg, child, child_msg, grandchild, grandchild_msg


# --- open_turn refusal ---------------------------------------------------


def test_posting_to_a_child_session_is_409(agent_client, db: Session) -> None:
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent, status="streaming")
    child = _add_session(
        db, user, project, subagent_name="fixture", parent_message_id=parent_msg.id
    )
    db.commit()

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{child.id}/messages", json={"content": "hi"}
    )

    assert r.status_code == 409
    assert r.json()["detail"] == "This session belongs to a subagent and is read-only."


def test_patch_and_activate_skill_on_a_child_session_still_work(
    agent_client, db: Session
) -> None:
    """Inert-but-allowed: neither writes anything the model relies on."""
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent)
    child = _add_session(
        db, user, project, subagent_name="fixture", parent_message_id=parent_msg.id
    )
    db.commit()

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{child.id}", json={"name": "renamed"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "renamed"
    assert r.json()["subagent_name"] == "fixture"

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{child.id}/activate-skill", json={"skill": "study"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["active_skill"] == "study"


# --- listing ---------------------------------------------------------------


def test_default_listing_hides_child_sessions(agent_client, db: Session) -> None:
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent)
    child = _add_session(
        db, user, project, subagent_name="fixture", parent_message_id=parent_msg.id
    )
    db.commit()

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/")

    assert r.status_code == 200
    ids = {row["id"] for row in r.json()}
    assert str(parent.id) in ids
    assert str(child.id) not in ids


def test_parent_message_listing_returns_exactly_its_children(
    agent_client, db: Session
) -> None:
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent)
    other_msg = _add_message(db, parent)
    child = _add_session(
        db,
        user,
        project,
        subagent_name="fixture",
        parent_message_id=parent_msg.id,
        dispatch_call_id="call-1",
    )
    other_child = _add_session(
        db, user, project, subagent_name="other", parent_message_id=other_msg.id
    )
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/", params={"parent_message": str(parent_msg.id)}
    )

    assert r.status_code == 200
    rows = r.json()
    assert [row["id"] for row in rows] == [str(child.id)]
    assert str(other_child.id) not in [row["id"] for row in rows]
    row = rows[0]
    assert row["subagent_name"] == "fixture"
    assert row["parent_message_id"] == str(parent_msg.id)
    assert row["parent_session_id"] == str(parent.id)


def test_parent_message_listing_is_still_user_scoped(
    agent_client, other_user_client, db: Session
) -> None:
    """A stranger's ``parent_message`` query never surfaces the caller's own
    children, same privacy boundary as the default listing."""
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent)
    _add_session(
        db, user, project, subagent_name="fixture", parent_message_id=parent_msg.id
    )
    db.commit()

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/", params={"parent_message": str(parent_msg.id)}
    )

    assert r.status_code == 200
    assert r.json() == []


# --- descendant_sessions / cancel_session_turns / delete_agent_session -----


def test_descendant_sessions_returns_the_whole_tree(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent, _, child, _, grandchild, _ = _build_tree(db, user, project)

    result = descendant_sessions(db, parent)

    assert {s.id for s in result} == {child.id, grandchild.id}


def test_descendant_sessions_is_empty_for_a_childless_session(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = _add_session(db, user, project)
    db.commit()

    assert descendant_sessions(db, session) == []


def test_cancel_session_turns_cancels_the_session_and_every_descendant(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent, parent_msg, _, child_msg, _, grandchild_msg = _build_tree(db, user, project)

    turns = Mock(spec=TurnRegistry)
    turns.cancel.return_value = True

    cancelled = cancel_session_turns(db, parent, turns)

    assert cancelled is True
    cancelled_ids = {call.args[0] for call in turns.cancel.call_args_list}
    assert cancelled_ids == {parent_msg.id, child_msg.id, grandchild_msg.id}


def test_cancel_session_turns_ignores_non_streaming_messages(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    _add_message(db, parent, status="complete")
    db.commit()

    turns = Mock(spec=TurnRegistry)

    assert cancel_session_turns(db, parent, turns) is False
    turns.cancel.assert_not_called()


def test_delete_agent_session_removes_the_whole_tree(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent, parent_msg, child, child_msg, grandchild, grandchild_msg = _build_tree(
        db, user, project
    )

    turns = Mock(spec=TurnRegistry)
    turns.cancel.return_value = True

    delete_agent_session(parent, db, turns)

    with new_session() as fresh:
        assert fresh.get(AgentSession, parent.id) is None
        assert fresh.get(AgentSession, child.id) is None
        assert fresh.get(AgentSession, grandchild.id) is None

    # The session's own streaming turn is cancelled alongside every
    # descendant's, so nothing it could still dispatch keeps running once its
    # row is gone.
    cancelled_ids = {call.args[0] for call in turns.cancel.call_args_list}
    assert cancelled_ids == {parent_msg.id, child_msg.id, grandchild_msg.id}


def test_delete_agent_session_without_a_registry_still_deletes(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent, _, child, _, grandchild, _ = _build_tree(db, user, project)

    delete_agent_session(parent, db)

    with new_session() as fresh:
        assert fresh.get(AgentSession, parent.id) is None
        assert fresh.get(AgentSession, child.id) is None
        assert fresh.get(AgentSession, grandchild.id) is None


# --- routes delegating to the cascade --------------------------------------


def test_delete_session_route_cascades(agent_client, db: Session) -> None:
    user = admin_user(db)
    project = add_project(db, user)
    parent, _, child, _, grandchild, _ = _build_tree(db, user, project)
    # Captured before the route deletes the rows through its own DB session:
    # `db`'s prior commit left these instances expired, and refreshing an
    # attribute on one whose row a different session already deleted raises
    # ObjectDeletedError instead of just reading the id we already have.
    parent_id, child_id, grandchild_id = parent.id, child.id, grandchild.id

    r = agent_client.delete(f"{AGENT_PREFIX}/sessions/{parent_id}")

    assert r.status_code == 204
    with new_session() as fresh:
        assert fresh.get(AgentSession, parent_id) is None
        assert fresh.get(AgentSession, child_id) is None
        assert fresh.get(AgentSession, grandchild_id) is None


def test_admin_delete_route_cascades(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent, _, child, _, grandchild, _ = _build_tree(db, user, project)
    parent_id, child_id, grandchild_id = parent.id, child.id, grandchild.id

    r = TestClient(app).delete(f"/admin/sessions/{parent_id}")

    assert r.status_code == 204
    with new_session() as fresh:
        assert fresh.get(AgentSession, parent_id) is None
        assert fresh.get(AgentSession, child_id) is None
        assert fresh.get(AgentSession, grandchild_id) is None
