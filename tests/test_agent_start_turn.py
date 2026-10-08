"""`start_turn`, the one way a turn starts, chat and monitor resume alike:
buffer reserved before the streaming row commits, a Stop during the open
honoured.

The window between the commit and the spawn is held open by a gated open
step, then probed over HTTP the way a second tab or the session poll would.
"""

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import pypsa_app.backend.services.agent.turns as turns
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    MonitorKind,
    Run,
    RunStatus,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.client import TurnEvent
from pypsa_app.backend.services.agent.monitors import (
    arm_monitor,
    claim_deliveries,
    evaluate_monitors,
)
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.agent.turn_open import (
    AssistantUnavailableError,
    open_interactive_turn,
    start_turn,
)
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
WAIT = 5


@pytest.fixture(autouse=True)
def _isolate_discovery():
    llm._discovery_cache.clear()
    yield
    llm._discovery_cache.clear()


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((agent_router, AGENT_PREFIX), agent_service_secret="test-secret")


@pytest.fixture
def stream_calls(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Stub the provider stream with a short answer, recording every call."""
    calls: list[object] = []

    async def fake_stream(payload: object) -> AsyncIterator[TurnEvent]:
        calls.append(payload)
        yield TurnEvent("text-delta", {"delta": "answer"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    return calls


def _ready(monkeypatch: pytest.MonkeyPatch) -> None:
    with new_session() as db:
        runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
        stub_models_fetch(monkeypatch, {"data": [{"id": "m1"}]})
        seed_agent_models(db, "m1")


def _new_session() -> uuid.UUID:
    with new_session() as db:
        user = admin_user(db)
        project = add_project(db, user)
        session = AgentSession(user_id=user.id, project_id=project.id, name="chat")
        db.add(session)
        db.commit()
        return session.id


def _status(message_id: uuid.UUID) -> MessageStatus | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        return None if row is None else row.status


class _Gate:
    """An open step that commits the turn's rows, then holds until released."""

    def __init__(self, session_id: uuid.UUID) -> None:
        self.session_id = session_id
        self.committed = threading.Event()
        self.release = threading.Event()
        self.message_id: uuid.UUID | None = None

    def __call__(self, message_id: uuid.UUID) -> TurnSpec:
        self.message_id = message_id
        with new_session() as db:
            session = db.get(AgentSession, self.session_id)
            spec = open_interactive_turn(db, session, "hi", message_id)
        self.committed.set()
        self.release.wait(WAIT)
        return spec

    async def held(self) -> uuid.UUID:
        assert await asyncio.to_thread(self.committed.wait, WAIT)
        assert self.message_id is not None
        return self.message_id


async def _settle(app: FastAPI, message_id: uuid.UUID) -> None:
    task = app.state.turns.task(message_id)
    if task is not None:
        await asyncio.wait_for(task, WAIT)


async def test_a_stream_opened_during_start_tails_the_turn(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, stream_calls: list[object]
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()
    gate = _Gate(session_id)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        started = asyncio.create_task(start_turn(app.state.turns, gate))
        message_id = await gate.held()

        events = asyncio.create_task(
            client.get(
                f"{AGENT_PREFIX}/sessions/{session_id}/events",
                params={"message": str(message_id)},
            )
        )
        await asyncio.sleep(0.2)
        assert not events.done()
        assert _status(message_id) == MessageStatus.STREAMING

        second = await client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "b"}
        )
        assert second.status_code == 409

        gate.release.set()
        assert await asyncio.wait_for(started, WAIT) == message_id
        body = (await asyncio.wait_for(events, WAIT)).text
        await _settle(app, message_id)

    assert "event: text-delta" in body
    assert body.endswith("event: done\ndata: {}\n\n")
    assert _status(message_id) == MessageStatus.COMPLETE
    assert len(stream_calls) == 1


async def test_a_stop_during_start_cancels_the_turn_before_it_runs(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, stream_calls: list[object]
) -> None:
    _ready(monkeypatch)
    session_id = _new_session()
    gate = _Gate(session_id)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        started = asyncio.create_task(start_turn(app.state.turns, gate))
        message_id = await gate.held()

        events = asyncio.create_task(
            client.get(
                f"{AGENT_PREFIX}/sessions/{session_id}/events",
                params={"message": str(message_id)},
            )
        )
        cancelled = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}

        gate.release.set()
        assert await asyncio.wait_for(started, WAIT) == message_id
        body = (await asyncio.wait_for(events, WAIT)).text

    assert body.endswith("event: done\ndata: {}\n\n")
    assert _status(message_id) == MessageStatus.CANCELLED
    assert stream_calls == []


async def test_a_turn_that_fails_to_open_leaves_nothing_behind(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, stream_calls: list[object]
) -> None:
    """No assistant is configured yet, so the open step refuses."""
    session_id = _new_session()
    opened: list[uuid.UUID] = []

    def open_fn(message_id: uuid.UUID) -> TurnSpec:
        opened.append(message_id)
        with new_session() as db:
            session = db.get(AgentSession, session_id)
            return open_interactive_turn(db, session, "hi", message_id)

    with pytest.raises(AssistantUnavailableError):
        await start_turn(app.state.turns, open_fn)

    (message_id,) = opened
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        events = await client.get(
            f"{AGENT_PREFIX}/sessions/{session_id}/events",
            params={"message": str(message_id)},
        )
        assert events.status_code == 404

        _ready(monkeypatch)
        sent = await client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "b"}
        )
        assert sent.status_code == 200
        await _settle(app, uuid.UUID(sent.json()["message_id"]))

    assert _status(message_id) is None


@pytest.mark.prefect
async def test_a_resume_turn_streams_to_a_stream_opened_at_once(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session poll can pick up a resume turn's live id at its very first
    moment. That stream tails the turn, and the row ends complete."""
    _ready(monkeypatch)
    session_id = _new_session()
    proceed = asyncio.Event()

    async def held_stream(payload: object) -> AsyncIterator[TurnEvent]:
        await proceed.wait()
        yield TurnEvent("text-delta", {"delta": "picked up"})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", held_stream)
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        run = Run(
            id=uuid.uuid4(),
            project_id=session.project_id,
            workflow="pypsa-eur",
            status=RunStatus.COMPLETED,
            exit_code=0,
        )
        db.add(run)
        db.commit()
        arm_monitor(
            db,
            session=session,
            kind=MonitorKind.RUN,
            subject_id=run.id,
            name="a.yaml",
            message="watching",
        )
    await evaluate_monitors()
    (delivery,) = claim_deliveries()

    await start_resume_turn(delivery, app.state.turns)

    with new_session() as db:
        message_id = db.scalar(
            select(AgentMessage.id).where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "assistant",
            )
        )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        events = asyncio.create_task(
            client.get(
                f"{AGENT_PREFIX}/sessions/{session_id}/events",
                params={"message": str(message_id)},
            )
        )
        await asyncio.sleep(0.2)
        assert not events.done()
        assert _status(message_id) == MessageStatus.STREAMING

        proceed.set()
        body = (await asyncio.wait_for(events, WAIT)).text
        await _settle(app, message_id)

    assert "picked up" in body
    assert _status(message_id) == MessageStatus.COMPLETE
