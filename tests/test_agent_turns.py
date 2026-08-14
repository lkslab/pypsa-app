"""Turn buffer replay and turn runner persistence."""

import asyncio
import contextlib
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent_turns as turns
from pypsa_app.backend.models import AgentMessage, AgentSession, User, UserRole
from pypsa_app.backend.services.agent_client import TurnEvent
from pypsa_app.backend.services.agent_turns import TurnBuffer


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def seed_streaming_message(db: Session) -> tuple[User, AgentSession, AgentMessage]:
    test_user = add_user(db)
    session = AgentSession(user_id=test_user.id, name="x")
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()
    return test_user, session, msg


def test_build_payload_app_base_url_falls_back_to_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "agent_app_url", None)
    monkeypatch.setattr(turns.settings, "base_url", "http://localhost:5173")
    payload = turns._build_payload(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), [])
    assert payload["app"]["base_url"] == "http://localhost:5173"


def test_build_payload_app_base_url_prefers_agent_app_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "agent_app_url", "http://172.17.0.1:8000")
    monkeypatch.setattr(turns.settings, "base_url", "http://localhost:5173")
    payload = turns._build_payload(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), [])
    assert payload["app"]["base_url"] == "http://172.17.0.1:8000"


async def test_buffer_replays_then_tails() -> None:
    buffer = TurnBuffer()
    await buffer.append(TurnEvent("text-delta", {"delta": "a"}))

    received: list[str] = []

    async def consume() -> None:
        received.extend(
            [event.data.get("delta", event.event) async for event in buffer.subscribe()]
        )

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    await buffer.append(TurnEvent("text-delta", {"delta": "b"}))
    await buffer.close()
    await asyncio.wait_for(task, 1)
    assert received == ["a", "b"]


async def test_run_turn_persists_message(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_user = add_user(db)
    session = AgentSession(user_id=test_user.id, name="x")
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(msg)
    db.commit()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Hel"})  # codespell:ignore hel
        yield TurnEvent("text-delta", {"delta": "lo"})
        yield TurnEvent("tool-call", {"id": "t1", "name": "list_networks", "args": {}})
        yield TurnEvent(
            "tool-result",
            {"id": "t1", "name": "list_networks", "summary": "2 networks"},
        )
        yield TurnEvent("usage", {"input_tokens": 10, "output_tokens": 5})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    turns.start_turn(
        session_id=session.id, message_id=msg.id, user_id=test_user.id, history=[]
    )
    await asyncio.wait_for(turns._tasks[msg.id], 5)

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "complete"
    assert saved.output_tokens == 5
    types = [p["type"] for p in saved.parts["parts"]]
    assert types == ["text", "tool-call"]
    assert saved.parts["parts"][0]["text"] == "Hello"
    assert saved.parts["parts"][1]["summary"] == "2 networks"


async def test_upstream_done_not_duplicated(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upstream `done` must reach subscribers exactly once, not twice."""
    test_user, session, msg = seed_streaming_message(db)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    turns.start_turn(
        session_id=session.id, message_id=msg.id, user_id=test_user.id, history=[]
    )
    task = turns._tasks[msg.id]
    buffer = turns.get_buffer(msg.id)
    events = [event async for event in buffer.subscribe()]
    await asyncio.wait_for(task, 5)

    done_events = [event for event in events if event.event == "done"]
    assert len(done_events) == 1


async def test_persist_failure_still_cleans_up_registries(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash in persistence must not leak the task/buffer registries."""
    test_user, session, msg = seed_streaming_message(db)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "hi"})
        yield TurnEvent("done", {})

    def broken_persist(message_id, acc):
        error_message = "db is down"
        raise RuntimeError(error_message)

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(turns, "_persist", broken_persist)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    turns.start_turn(
        session_id=session.id, message_id=msg.id, user_id=test_user.id, history=[]
    )
    task = turns._tasks[msg.id]
    await asyncio.wait_for(task, 5)

    assert msg.id not in turns._tasks
    assert msg.id not in turns._buffers


async def test_double_cancel_does_not_abort_cleanup(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second cancel_turn() during cleanup must no-op instead of re-cancelling."""
    test_user, session, msg = seed_streaming_message(db)

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Hel"})  # codespell:ignore hel
        await asyncio.Event().wait()  # blocks until the task is cancelled

    recancel_results: list[bool] = []
    original_append = TurnBuffer.append

    async def append_and_recancel(self: TurnBuffer, event: TurnEvent) -> None:
        if event.event == "error" and event.data.get("kind") == "cancelled":
            # Simulate a second, concurrent cancel request arriving while
            # the first cancellation is still being handled.
            recancel_results.append(turns.cancel_turn(msg.id))
        await original_append(self, event)

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(TurnBuffer, "append", append_and_recancel)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    turns.start_turn(
        session_id=session.id, message_id=msg.id, user_id=test_user.id, history=[]
    )
    task = turns._tasks[msg.id]
    await asyncio.sleep(0.01)
    assert turns.cancel_turn(msg.id) is True

    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert recancel_results == [False]
    assert msg.id not in turns._tasks
    assert msg.id not in turns._buffers

    db.expire_all()
    saved = db.get(AgentMessage, msg.id)
    assert saved.status == "cancelled"
