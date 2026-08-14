"""Agent route authorization and back-channel behavior."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import AgentMessage, Report, User, UserRole
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent and version routers mounted at their production prefixes,
    with the agent settings the token helpers (module singleton) need.
    """
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (version_router, f"{API_V1_PREFIX}/version"),
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database.

    A fresh app rather than swapping the shared app's override in place,
    since the two clients need to act as distinct users in the same test.
    """
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    return TestClient(other_app)


def test_backchannel_rejects_bad_token(agent_client: TestClient) -> None:
    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"name": "R", "markdown": "## A\nx"},
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


def test_backchannel_creates_report(agent_client: TestClient, db: Session) -> None:
    test_user = add_user(db)
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.post(
        f"{AGENT_PREFIX}/reports",
        json={"name": "Capacity study", "markdown": "## Findings\nWind dominates."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    report = db.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.user_id == test_user.id
    assert report.content["sections"][0]["title"] == "Findings"


def test_backchannel_lists_networks(agent_client: TestClient, db: Session) -> None:
    test_user = add_user(db)
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.get(
        f"{AGENT_PREFIX}/networks", headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200
    assert isinstance(r.json(), list)


def _create_session(agent_client) -> str:
    r = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "chat"})
    assert r.status_code == 201
    return r.json()["id"]


def test_session_crud(agent_client) -> None:
    session_id = _create_session(agent_client)
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    assert [s["id"] for s in listed] == [session_id]
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 204
    )
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def test_other_users_session_is_404(agent_client, other_user_client) -> None:
    session_id = _create_session(agent_client)
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_post_message_starts_turn(agent_client, monkeypatch) -> None:
    started: dict = {}

    def fake_start_turn(**kwargs) -> None:
        started.update(kwargs)

    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", fake_start_turn
    )
    session_id = _create_session(agent_client)
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hello"}
    )
    assert r.status_code == 200
    assert started["history"] == [{"role": "user", "content": "hello"}]

    messages = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["status"] == "streaming"
    assert messages[1]["id"] == r.json()["message_id"]


def test_second_message_while_streaming_conflicts(agent_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", lambda **kw: None
    )
    session_id = _create_session(agent_client)
    agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "a"}
    )
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "b"}
    )
    assert r.status_code == 409


def test_events_for_finished_turn_replays_done(agent_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", lambda **kw: None
    )
    session_id = _create_session(agent_client)
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "a"}
    )
    message_id = r.json()["message_id"]
    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={message_id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert "event: done" in body


def test_events_for_orphaned_streaming_message_self_heals(
    agent_client, db: Session
) -> None:
    """No buffer and no start_turn means the process restarted mid-turn: the row
    would otherwise stay "streaming" forever and a resuming client would re-arm
    the same dead id on every load."""
    session_id = _create_session(agent_client)
    orphan = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(orphan)
    db.commit()
    db.refresh(orphan)

    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={orphan.id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert "event: done" in body

    db.refresh(orphan)
    assert orphan.status == "error"


def test_events_cannot_tail_another_users_live_buffer(
    agent_client, other_user_client, db: Session, monkeypatch
) -> None:
    """A live buffer is keyed only by message id (process-global); the route
    must still reject subscribing to it through a session the caller does not
    own, even while the turn is actively streaming (not yet orphaned)."""
    a_session_id = _create_session(agent_client)
    a_message = AgentMessage(
        session_id=uuid.UUID(a_session_id),
        role="assistant",
        parts={},
        status="streaming",
    )
    db.add(a_message)
    db.commit()
    db.refresh(a_message)

    class _StubBuffer:
        async def subscribe(self):
            return
            yield  # pragma: no cover - never reached, makes this an async generator

    def fake_get_buffer(message_id):
        return _StubBuffer() if message_id == a_message.id else None

    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.get_buffer", fake_get_buffer
    )

    b_session_id = other_user_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "b-chat"}
    ).json()["id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{b_session_id}/events?message={a_message.id}"
    )
    assert r.status_code == 404

    db.refresh(a_message)
    assert a_message.status == "streaming", "must not touch another user's live turn"


def test_version_reports_agent_enabled(agent_client) -> None:
    assert agent_client.get(f"{API_V1_PREFIX}/version/").json()["agent_enabled"] is True


def test_agent_router_absent_without_agent_settings() -> None:
    """Closes a Task 8 review gap: the agent router only mounts once configured."""
    client = TestClient(create_app(Settings()))
    r = client.get(f"{AGENT_PREFIX}/sessions/", headers={"Accept": "application/json"})
    assert r.status_code == 404
