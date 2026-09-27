"""A subagent's own child session is read-only and hidden from the default
listing, stopping or deleting the parent reaches into the whole tree, and the
dispatch back channel spawns one for real.

Route-level behavior (refusals, listing, dispatch) goes through the app test
client. The cascade itself (``descendant_sessions``, ``cancel_session_turns``,
``delete_agent_session``) and the depth walk are exercised directly against
ORM-built child trees.
"""

import asyncio
import uuid
from typing import TYPE_CHECKING
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from agent.subagents import DEPTH_CAP

if TYPE_CHECKING:
    from pypsa_app.backend.services.agent.turn_spec import TurnSpec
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
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.agent import turns as turns_module
from pypsa_app.backend.services.agent.client import TurnEvent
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
)
from pypsa_app.backend.services.agent.turn_open import subagent_block, subagent_depth
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.figure_bundles import FigureMeta, create_bundle
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.agent_token import mint_turn_token
from tests.helpers.subagents import registered_fixture
from tests.helpers.users import add_member, add_project, add_user, admin_user
from tests.test_figure_bundles import VALID_FIGURE_JSON

__all__ = ["registered_fixture"]

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (admin_router, "/admin"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_app_url="http://api:8000",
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


# --- open_interactive_turn refusal ---------------------------------------------------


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


def test_adding_a_finding_on_a_subagent_session_is_409(
    agent_client: TestClient, db: Session
) -> None:
    """A subagent's own child session never creates a Findings report of its
    own -- only the parent session's exists."""
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    parent_msg = _add_message(db, parent, status="streaming")
    child = _add_session(
        db, user, project, subagent_name="fixture", parent_message_id=parent_msg.id
    )
    db.commit()
    token = _mint_turn_for_session(db, user, child)
    figure_id = create_bundle(
        project,
        figure_json=VALID_FIGURE_JSON,
        script="",
        meta=FigureMeta(title="Chart", networks="custom", session_id=child.id),
    )

    r = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks",
        json={"figure_id": figure_id, "headline": "Wind dominates"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 409


def test_patch_and_activate_agent_on_a_child_session_still_work(
    agent_client, db: Session
) -> None:
    """Inert but allowed, neither writes anything the model relies on."""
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
        f"{AGENT_PREFIX}/sessions/{child.id}/activate-agent", json={"agent": "study"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["active_agent"] == "study"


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
    # Captured before the route deletes the rows through its own DB session.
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


def test_subagent_block_raises_when_opening_input_part_is_missing(
    db: Session,
) -> None:
    """A subagent session with no opening ``subagent-input`` part is a data
    error, not a silent empty input."""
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
    db.commit()

    with pytest.raises(ValueError, match="opening subagent-input part"):
        subagent_block(db, child)


# --- dispatch_subagent / the back-channel route --------------------------------


def _mint_turn_for_session(db: Session, user: User, session: AgentSession) -> str:
    """A turn token for an already-built ``session``, without going through
    ``open_interactive_turn`` (which refuses to post to a subagent's own
    child session)."""
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id)


def test_dispatch_creates_child_session_and_rows(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    # The real turn never runs here (no agent service is reachable in this
    # test), only the dispatch-time rows this assertion cares about.
    monkeypatch.setattr(app.state.turns, "start", lambda spec: None)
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


def test_dispatch_starts_the_child_turn_with_the_expected_spec(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    calls: list[TurnSpec] = []
    monkeypatch.setattr(app.state.turns, "start", lambda spec: calls.append(spec))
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
    spec = calls[0]
    assert spec.session_id == uuid.UUID(r.json()["session_id"])
    assert spec.history == []
    assert spec.prompt == ""
    assert spec.model == "gpt-test"
    assert spec.instructions is None
    assert spec.active_agent is None
    assert spec.monitors == {"armed": [], "notes": []}
    assert spec.subagent == {
        "name": "fixture_scout",
        "input": {"question": "why"},
        "call_id": "c-1",
        "depth": 1,
    }


def test_dispatch_duplicate_call_id_is_409(
    agent_client: TestClient, app: FastAPI, db: Session, monkeypatch
) -> None:
    monkeypatch.setattr(app.state.turns, "start", lambda spec: None)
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
    # depth-2 chain, consultant -> child (depth 1) -> grandchild (depth 2).
    _, _, _, _, grandchild, _ = _build_tree(db, user, project)
    token = _mint_turn_for_session(db, user, grandchild)

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {}, "call_id": None},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422
    assert r.json()["detail"] == f"subagent depth cap of {DEPTH_CAP} exceeded"


def test_dispatch_past_the_depth_cap_leaves_no_child_session_row(
    agent_client: TestClient, db: Session
) -> None:
    """The depth check runs before the child session is even created, so a
    refused dispatch never creates a stray row."""
    user = admin_user(db)
    project = add_project(db, user)
    _, _, _, _, grandchild, _ = _build_tree(db, user, project)
    token = _mint_turn_for_session(db, user, grandchild)
    before = db.query(AgentSession).count()

    r = agent_client.post(
        f"{AGENT_PREFIX}/subagents",
        json={"name": "fixture_scout", "input": {}, "call_id": None},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422
    assert db.query(AgentSession).count() == before


def test_dispatch_failure_before_commit_leaves_no_child_session_row(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One transaction throughout dispatch: the child session's own flush,
    the opening core's flush, and `arm_monitor`'s commit. A failure anywhere
    before that commit -- here, `arm_monitor` itself raising -- must roll
    back the whole thing, not strand a child session with nothing watching
    it."""

    def boom_arm_monitor(*args: object, **kwargs: object) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(
        "pypsa_app.backend.services.agent.subagents.arm_monitor", boom_arm_monitor
    )
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    token = _mint_turn_for_session(db, user, parent)
    before = db.query(AgentSession).count()

    with pytest.raises(RuntimeError):
        agent_client.post(
            f"{AGENT_PREFIX}/subagents",
            json={"name": "fixture_scout", "input": {"question": "why"}},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert db.query(AgentSession).count() == before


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

    # grandchild's own message from `_build_tree` is already streaming,
    # standing in for the turn attempting this depth-capped dispatch.
    _, _, _, _, _grandchild, deep_turn = _build_tree(db, user, project)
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


def test_dispatch_turn_start_failure_settles_child_to_interrupted(
    agent_client: TestClient,
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`turns.start` raising after dispatch has already committed the child
    session, its streaming assistant row and the parent's armed monitor must
    not strand that row at `streaming` forever -- left there, it would only
    settle at the monitor's own expiry. The route settles it through
    `abandon_turn`, the same helper the interactive chat route uses for its
    own turns.start failures, so the parent's armed monitor fires on the next
    reconcile tick instead."""

    def boom(spec: object) -> None:
        error_message = "registry blew up"
        raise RuntimeError(error_message)

    monkeypatch.setattr(app.state.turns, "start", boom)
    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    token = _mint_turn_for_session(db, user, parent)

    with pytest.raises(RuntimeError):
        agent_client.post(
            f"{AGENT_PREFIX}/subagents",
            json={
                "name": "fixture_scout",
                "input": {"question": "why"},
                "call_id": "c-fail",
            },
            headers={"Authorization": f"Bearer {token}"},
        )

    child = (
        db.query(AgentSession).filter(AgentSession.dispatch_call_id == "c-fail").one()
    )
    message = (
        db.query(AgentMessage)
        .filter(AgentMessage.session_id == child.id, AgentMessage.role == "assistant")
        .one()
    )
    assert message.status == "interrupted"
    assert message.completed_at is not None


# --- end-to-end walk: dispatch -> fake-streamed child -> reconcile -> resume --


async def _await_child_turn(
    app: FastAPI, db: Session, message_id: uuid.UUID
) -> AgentMessage:
    """Wait for the child turn started by dispatch to finish persisting.

    `TurnRegistry` drops a message id from its own task map (see
    `_run_turn`'s `finally`) a beat before `_persist` actually writes the
    row, so a `.task(message_id) is None` check alone can race a `status`
    still "streaming". Poll past that window too, on the same loop the
    background task runs on so it keeps making progress between polls.
    """
    task = app.state.turns.task(message_id)
    if task is not None:
        await asyncio.wait_for(task, 5)
    deadline = asyncio.get_event_loop().time() + 5
    while True:
        message = db.get(AgentMessage, message_id)
        db.refresh(message)
        if message.status != "streaming":
            return message
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError(f"child turn {message_id} never left streaming")
        await asyncio.sleep(0.01)


async def test_dispatch_to_fired_resume_delivers_one_event_and_one_turn(
    registered_fixture, app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole loop a fired subagent monitor closes, dispatch spawns a
    child session with its own real turn (only ``stream_turn`` is faked), one
    reconcile pass fires the watch once that turn completes, and the claimed
    delivery carries the brief back into the parent as one event message plus
    one resume turn. A second child fired in the same pass coalesces into
    that same event message and turn instead of a second pair.
    """
    envelope = {
        "output": {"summary": "the fixture brief text", "confidence": "high"},
        "error": None,
        "requests": 1,
        "input_tokens": 10,
        "output_tokens": 20,
    }

    async def fake_stream(payload: dict) -> object:
        yield TurnEvent("output", envelope)
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns_module, "stream_turn", fake_stream)

    user = admin_user(db)
    project = add_project(db, user)
    parent = _add_session(db, user, project)
    token = _mint_turn_for_session(db, user, parent)

    transport = httpx.ASGITransport(app=app)
    monitor_ids: list[uuid.UUID] = []
    child_session_ids: list[uuid.UUID] = []
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        for call_id in ("c-1", "c-2"):
            r = await client.post(
                f"{AGENT_PREFIX}/subagents",
                json={
                    "name": "fixture_scout",
                    "input": {"question": "why"},
                    "call_id": call_id,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r.status_code == 201, r.text
            body = r.json()
            monitor_ids.append(uuid.UUID(body["monitor_id"]))
            child_session_ids.append(uuid.UUID(body["session_id"]))

            # The child session carries the three new columns and an opening
            # subagent-input event row.
            child = db.get(AgentSession, child_session_ids[-1])
            assert child is not None
            assert child.subagent_name == "fixture_scout"
            assert child.dispatch_call_id == call_id
            assert child.parent_message_id is not None

            monitor = db.get(AgentMonitor, monitor_ids[-1])
            assert monitor is not None
            child_message_id = monitor.subject_id

            # Let the real (only stream_turn-faked) child turn run to
            # completion before dispatching the next one.
            child_message = await _await_child_turn(app, db, child_message_id)
            assert child_message.status == "complete"
            assert child_message.completed_at is not None
            output_parts = [
                p for p in child_message.parts["parts"] if p["type"] == "output"
            ]
            assert output_parts == [{"type": "output", "envelope": envelope}]

    # Capture the resume turn's start call instead of letting a second real
    # turn run. The reconcile pass below is what fires the two monitors.
    resume_calls: list[TurnSpec] = []
    monkeypatch.setattr(
        app.state.turns, "start", lambda spec: resume_calls.append(spec)
    )

    await monitors_module.evaluate_monitors()
    for monitor_id in monitor_ids:
        refreshed = db.get(AgentMonitor, monitor_id)
        db.refresh(refreshed)
        assert refreshed.state == MonitorState.FIRED

    deliveries = monitors_module.claim_deliveries()
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert delivery.session_id == parent.id
    assert set(delivery.monitor_ids) == set(monitor_ids)

    await resume_module.start_resume_turn(delivery, app.state.turns)

    assert len(resume_calls) == 1
    spec = resume_calls[0]
    assert spec.session_id == parent.id
    assert "the fixture brief text" in spec.prompt
    assert spec.subagent is None

    parent_refreshed = db.get(AgentSession, parent.id)
    db.refresh(parent_refreshed)
    event_messages = [m for m in parent_refreshed.messages if m.role == "event"]
    assert len(event_messages) == 1
    ref_parts = [
        p for p in event_messages[0].parts["parts"] if p["type"] == "subagent-ref"
    ]
    assert {p["session_id"] for p in ref_parts} == {str(s) for s in child_session_ids}
    assert len(ref_parts) == 2
    assistant_messages = [
        m
        for m in parent_refreshed.messages
        if m.role == "assistant" and m.status == "streaming"
    ]
    assert len(assistant_messages) == 1
