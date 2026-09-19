"""A subagent's own child session is read-only and hidden from the default
listing, stopping or deleting the parent reaches into the whole tree, and the
dispatch back channel spawns one for real.

Route-level behavior (refusals, listing, dispatch) goes through the app test
client; the cascade itself (``descendant_sessions``, ``cancel_session_turns``,
``delete_agent_session``) and the depth walk are exercised directly against
ORM-built child trees.
"""

import uuid
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from agent.subagents import DEPTH_CAP
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Project,
    ProjectRole,
    User,
)
from pypsa_app.backend.services.agent.monitors import TASK_DEFAULT_TIMEOUT
from pypsa_app.backend.services.agent.session import (
    cancel_session_turns,
    delete_agent_session,
    descendant_sessions,
)
from pypsa_app.backend.services.agent.subagents import (
    AlreadyDispatchedError,
    SubagentDepthError,
    dispatch_subagent,
    subagent_block,
    subagent_depth,
)
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.users import add_member, add_project, add_user, admin_user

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


# --- subagent_depth ----------------------------------------------------------


def test_subagent_depth_is_zero_for_a_consultant_session(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = _add_session(db, user, project)
    db.commit()

    assert subagent_depth(db, session) == 0


def test_subagent_depth_is_one_for_a_direct_child(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    _, _, child, _, _, _ = _build_tree(db, user, project)

    assert subagent_depth(db, child) == 1


def test_subagent_depth_is_two_for_a_grandchild(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    _, _, _, _, grandchild, _ = _build_tree(db, user, project)

    assert subagent_depth(db, grandchild) == 2


# --- subagent_block ------------------------------------------------------------


def test_subagent_block_is_none_for_a_consultant_session(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = _add_session(db, user, project)
    db.commit()

    assert subagent_block(db, session) is None


def test_subagent_block_round_trips_the_dispatch_input(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent, status="streaming")
    child = _add_session(
        db,
        user,
        project,
        subagent_name="fixture",
        parent_message_id=parent_msg.id,
        dispatch_call_id="call-xyz",
    )
    event = AgentMessage(
        session_id=child.id,
        role="event",
        status="complete",
        parts={
            "version": 1,
            "parts": [
                {"type": "subagent-input", "input": {"question": "why", "detail": ""}}
            ],
        },
    )
    db.add(event)
    db.commit()

    block = subagent_block(db, child)

    assert block == {
        "name": "fixture",
        "input": {"question": "why", "detail": ""},
        "call_id": "call-xyz",
        "depth": 1,
    }


# --- dispatch_subagent / the back-channel route --------------------------------


def _mint_turn_for_session(db: Session, user: User, session: AgentSession) -> str:
    """A turn token for an already-built ``session``, without going through
    ``open_turn`` (which refuses to post to a subagent's own child session)."""
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id)


def test_dispatch_creates_child_session_and_rows(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    # The real turn never runs here (no agent service is reachable in this
    # test), only the dispatch-time rows this assertion cares about.
    monkeypatch.setattr(app.state.turns, "start", lambda **kw: None)
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    token = _mint_turn_for_session(db, user, parent)

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {"question": "why"}, "call_id": "c-1"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "fixture_scout"
    assert body["status"] == "dispatched"

    child = db.get(AgentSession, uuid.UUID(body["session_id"]))
    assert child is not None
    assert child.subagent_name == "fixture_scout"
    assert child.dispatch_call_id == "c-1"
    assert child.model == parent.model

    messages = (
        db.query(AgentMessage)
        .filter(AgentMessage.session_id == child.id)
        .order_by(AgentMessage.created_at)
        .all()
    )
    assert [m.role for m in messages] == ["event", "assistant"]
    assert messages[0].status == "complete"
    assert messages[0].parts["parts"][0] == {
        "type": "subagent-input",
        "input": {"question": "why"},
    }
    assert messages[1].status == "streaming"

    monitor = db.get(AgentMonitor, uuid.UUID(body["monitor_id"]))
    assert monitor is not None
    assert monitor.session_id == parent.id
    assert monitor.subject_id == messages[1].id
    assert monitor.kind == MonitorKind.SUBAGENT
    assert monitor.state == MonitorState.ARMED
    assert monitor.deadline is not None
    # created_at and the deadline are stamped from two separate ``utcnow()``
    # calls a beat apart, so compare with a tolerance rather than for equality.
    drift = abs(
        (monitor.deadline - monitor.created_at) - TASK_DEFAULT_TIMEOUT
    ).total_seconds()
    assert drift < 5


def test_dispatch_starts_the_child_turn_with_the_expected_kwargs(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(app.state.turns, "start", lambda **kw: calls.append(kw))
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent.model = "gpt-test"
    db.commit()
    token = _mint_turn_for_session(db, user, parent)

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {"question": "why"}, "call_id": "c-1"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert len(calls) == 1
    kwargs = calls[0]
    assert kwargs["session_id"] == uuid.UUID(r.json()["session_id"])
    assert kwargs["history"] == []
    assert kwargs["prompt"] == ""
    assert kwargs["model"] == "gpt-test"
    assert kwargs["instructions"] is None
    assert kwargs["active_skill"] is None
    assert kwargs["monitors"] is None
    assert kwargs["subagent"] == {
        "name": "fixture_scout",
        "input": {"question": "why"},
        "call_id": "c-1",
        "depth": 1,
    }


def test_dispatch_duplicate_call_id_is_409(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    monkeypatch.setattr(app.state.turns, "start", lambda **kw: None)
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    token = _mint_turn_for_session(db, user, parent)
    payload = {
        "name": "fixture_scout",
        "input": {"question": "why"},
        "call_id": "dup-1",
    }

    first = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert first.status_code == 201, first.text

    second = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )

    assert second.status_code == 409
    assert second.json()["detail"] == "already dispatched"


def test_dispatch_past_the_depth_cap_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = admin_user(db)
    project = add_project(db, user)
    # depth-2 chain: consultant -> child (depth 1) -> grandchild (depth 2).
    _, _, _, _, grandchild, _ = _build_tree(db, user, project)
    token = _mint_turn_for_session(db, user, grandchild)

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {}, "call_id": None},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422
    assert r.json()["detail"] == f"subagent depth cap of {DEPTH_CAP} exceeded"


def test_dispatch_bad_token_is_401(agent_client: TestClient) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {}},
        headers={"Authorization": "Bearer garbage"},
    )

    assert r.status_code == 401


def test_dispatch_viewer_token_is_403(agent_client: TestClient, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    session = _add_session(db, viewer, project)
    token = _mint_turn_for_session(db, viewer, session)

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {}},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 403


def test_dispatch_service_raises_domain_errors_directly(db: Session) -> None:
    """The service layer's own contract, independent of the HTTP mapping."""
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    turn = _add_message(db, parent, status="streaming")

    dispatch_subagent(
        db,
        turn=turn,
        user=user,
        project=project,
        name="fixture_scout",
        input_data={},
        call_id="only-once",
    )

    with pytest.raises(AlreadyDispatchedError):
        dispatch_subagent(
            db,
            turn=turn,
            user=user,
            project=project,
            name="fixture_scout",
            input_data={},
            call_id="only-once",
        )

    _, _, _, _, grandchild, _ = _build_tree(db, user, project)
    deep_turn = _add_message(db, grandchild, status="streaming")
    with pytest.raises(SubagentDepthError):
        dispatch_subagent(
            db,
            turn=deep_turn,
            user=user,
            project=project,
            name="fixture_scout",
            input_data={},
            call_id=None,
        )
