"""Turn buffer replay and turn runner persistence."""

import asyncio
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
        yield TurnEvent("text-delta", {"delta": "Hel"})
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
